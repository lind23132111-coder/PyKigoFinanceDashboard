"""YAML configuration loader for accounts and classification rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import yaml


@dataclass(frozen=True)
class OwnAccount:
    bank_code: str
    last4: str
    label: str = ""
    prefix: str = ""
    role: str = "checking"


@dataclass(frozen=True)
class OwnerConfig:
    owner: str
    gws_config_dir: str
    local_inbox_dir: str
    keychain_keys: dict[str, str] = field(default_factory=dict)
    own_accounts: list[OwnAccount] = field(default_factory=list)
    masked_names: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AccountsConfig:
    owners: dict[str, OwnerConfig]


@dataclass(frozen=True)
class ClassificationRule:
    pattern: str
    match_items: bool = False
    category: str | None = None
    paid_for: str | None = None
    goal_name: str | None = None


@dataclass(frozen=True)
class RecurringRule:
    id: str
    enabled: bool
    owner: str
    paid_for: str
    day_of_month: int
    store_name: str
    amount: float
    category: str | None = None
    goal_name: str | None = None
    start_month: str = "2026-12"


@dataclass(frozen=True)
class RulesConfig:
    store_aliases: dict[str, str] = field(default_factory=dict)
    multi_category_merchants: list[str] = field(default_factory=list)
    classification_rules: list[ClassificationRule] = field(default_factory=list)
    recurring_rules: list[RecurringRule] = field(default_factory=list)


def load_accounts_config(path: Path) -> AccountsConfig:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    owners: dict[str, OwnerConfig] = {}
    for name, raw in (data.get("owners") or {}).items():
        own_accounts = [
            OwnAccount(
                bank_code=str(a.get("bank_code", "")).strip(),
                last4=str(a.get("last4", "")).strip(),
                label=str(a.get("label", "")).strip(),
                prefix=str(a.get("prefix", "")).strip(),
                role=str(a.get("role", "checking")).strip() or "checking",
            )
            for a in (raw.get("own_accounts") or [])
        ]
        owners[name] = OwnerConfig(
            owner=name,
            gws_config_dir=str(raw.get("gws_config_dir", "")),
            local_inbox_dir=str(raw.get("local_inbox_dir", "")),
            keychain_keys={str(k): str(v) for k, v in (raw.get("keychain_keys") or {}).items()},
            own_accounts=own_accounts,
            masked_names=[str(n) for n in (raw.get("masked_names") or [])],
        )
    return AccountsConfig(owners=owners)


def load_rules_config(path: Path) -> RulesConfig:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cls_rules = [
        ClassificationRule(
            pattern=str(r["pattern"]),
            match_items=bool(r.get("match_items", False)),
            category=r.get("category"),
            paid_for=r.get("paid_for"),
            goal_name=r.get("goal_name"),
        )
        for r in (data.get("classification_rules") or [])
    ]
    rec_rules = [
        RecurringRule(
            id=str(r["id"]),
            enabled=bool(r.get("enabled", False)),
            owner=str(r["owner"]),
            paid_for=str(r.get("paid_for", "Both")),
            day_of_month=int(r.get("day_of_month", 1)),
            store_name=str(r["store_name"]),
            amount=float(r.get("amount", 0)),
            category=r.get("category"),
            goal_name=r.get("goal_name"),
            start_month=str(r.get("start_month", "2026-12")),
        )
        for r in (data.get("recurring_rules") or [])
    ]
    return RulesConfig(
        store_aliases={str(k): str(v) for k, v in (data.get("store_aliases") or {}).items()},
        multi_category_merchants=[str(m) for m in (data.get("multi_category_merchants") or [])],
        classification_rules=cls_rules,
        recurring_rules=rec_rules,
    )
