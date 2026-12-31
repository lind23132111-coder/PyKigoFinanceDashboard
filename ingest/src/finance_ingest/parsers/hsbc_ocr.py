"""In-memory macOS Apple Vision OCR helper for PDF statements with /Type3 outlined glyphs.

Security boundary:
- Encrypted PDF bytes are streamed strictly via stdin to the locally compiled Swift helper
  (`PDFDocument(data:)` in memory). Zero PDF files are ever written to disk.
- PDF passwords are passed via an isolated subprocess environment variable (never CLI argv).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import shutil
import subprocess
from typing import Any

logger = logging.getLogger("finance_ingest.parsers")

_CACHE_DIR = Path.home() / "Library" / "Caches" / "finance-ingest"

_SWIFT_OCR_SOURCE = r"""import Foundation
import PDFKit
import Vision
import AppKit

// Reads PDF bytes strictly from stdin (zero disk writes) and optional password from env var.
let pwdEnv = CommandLine.arguments.count >= 2 ? CommandLine.arguments[1] : "HSBC_PDF_PWD"
let password = ProcessInfo.processInfo.environment[pwdEnv] ?? ""

let pdfData = FileHandle.standardInput.readDataToEndOfFile()
guard !pdfData.isEmpty, let doc = PDFDocument(data: pdfData) else {
    fputs("Failed to load PDF from stdin\n", stderr)
    exit(2)
}
if doc.isLocked {
    if !doc.unlock(withPassword: password) {
        fputs("Failed to unlock PDF\n", stderr)
        exit(3)
    }
}

var results: [[String: Any]] = []
let scale: CGFloat = 2.5

for pIdx in 1..<doc.pageCount {
    guard let page = doc.page(at: pIdx) else { continue }
    let bounds = page.bounds(for: .mediaBox)
    let width = Int(bounds.width * scale)
    let height = Int(bounds.height * scale)

    let colorSpace = CGColorSpaceCreateDeviceRGB()
    guard let ctx = CGContext(
        data: nil, width: width, height: height,
        bitsPerComponent: 8, bytesPerRow: 0,
        space: colorSpace,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else { continue }

    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
    ctx.scaleBy(x: scale, y: scale)
    page.draw(with: .mediaBox, to: ctx)

    guard let cgImage = ctx.makeImage() else { continue }

    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.recognitionLanguages = ["zh-Hant", "en-US"]
    req.usesLanguageCorrection = false

    let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
    try? handler.perform([req])

    guard let obs = req.results else { continue }
    for ob in obs {
        guard let top = ob.topCandidates(1).first else { continue }
        let box = ob.boundingBox
        let yMid = Double((1.0 - (box.origin.y + box.size.height / 2.0)) * bounds.height)
        let xLeft = Double(box.origin.x * bounds.width)
        let xRight = Double((box.origin.x + box.size.width) * bounds.width)
        results.append([
            "page": pIdx + 1,
            "y_mid": round(yMid * 10) / 10,
            "x_left": round(xLeft * 10) / 10,
            "x_right": round(xRight * 10) / 10,
            "text": top.string,
        ])
    }
}

let jsonData = try JSONSerialization.data(withJSONObject: results, options: [])
FileHandle.standardOutput.write(jsonData)
"""


@dataclass(frozen=True)
class OcrTextBox:
    page: int
    y_mid: float
    x_left: float
    x_right: float
    text: str


def _ensure_compiled_ocr_binary() -> Path | None:
    """Compile the macOS Swift Vision OCR helper once into user cache dir."""
    if platform.system() != "Darwin":
        return None
    swiftc = shutil.which("swiftc")
    if not swiftc:
        logger.warning("swiftc not found; macOS Vision OCR unavailable")
        return None

    src_hash = hashlib.sha256(_SWIFT_OCR_SOURCE.encode("utf-8")).hexdigest()[:12]
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    bin_path = _CACHE_DIR / f"hsbc_vision_ocr_{src_hash}"
    if bin_path.exists() and os.access(bin_path, os.X_OK):
        return bin_path

    pid = os.getpid()
    src_path = _CACHE_DIR / f"hsbc_vision_ocr_{src_hash}.{pid}.swift"
    tmp_bin = _CACHE_DIR / f"hsbc_vision_ocr_{src_hash}.{pid}.tmp"
    src_path.write_text(_SWIFT_OCR_SOURCE, encoding="utf-8")
    try:
        subprocess.run(
            [swiftc, "-O", str(src_path), "-o", str(tmp_bin)],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        os.replace(tmp_bin, bin_path)
        return bin_path
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        err = getattr(exc, "stderr", "") or str(exc)
        logger.warning("Failed to compile macOS Vision OCR helper: %s", str(err)[:300])
        return None
    finally:
        src_path.unlink(missing_ok=True)
        tmp_bin.unlink(missing_ok=True)


def run_macos_vision_ocr_in_memory(
    pdf_bytes: bytes,
    password: str | None = None,
    *,
    timeout: float = 120.0,
) -> list[OcrTextBox]:
    """Run Apple Vision OCR on pages 2..N strictly in memory (stdin PDF bytes, env password)."""
    bin_path = _ensure_compiled_ocr_binary()
    if bin_path is None:
        return []

    env = dict(os.environ)
    env["HSBC_PDF_PWD"] = password or ""
    try:
        res = subprocess.run(
            [str(bin_path), "HSBC_PDF_PWD"],
            input=pdf_bytes,
            env=env,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        logger.warning("macOS Vision OCR helper timed out after %.1fs", timeout)
        return []

    if res.returncode != 0:
        logger.warning(
            "macOS Vision OCR helper exited with %d: %s",
            res.returncode,
            res.stderr.decode("utf-8", errors="ignore")[:200],
        )
        return []

    try:
        raw_items: Any = json.loads(res.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        logger.warning("macOS Vision OCR helper returned invalid JSON: %s", exc)
        return []
    if not isinstance(raw_items, list):
        logger.warning("macOS Vision OCR helper returned non-list JSON payload")
        return []

    return [
        OcrTextBox(
            page=int(item["page"]),
            y_mid=float(item["y_mid"]),
            x_left=float(item["x_left"]),
            x_right=float(item["x_right"]),
            text=str(item["text"]),
        )
        for item in raw_items
    ]
