import { createClient, SupabaseClient } from '@supabase/supabase-js';

let cachedAdminClient: SupabaseClient<any, any, any> | null | undefined;

export function getSupabaseAdmin(): SupabaseClient<any, any, any> | null {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        return null;
    }

    const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL?.trim();
    const serviceRoleKey = process.env.SUPABASE_SERVICE_ROLE_KEY?.trim();

    if (!supabaseUrl || !serviceRoleKey) {
        return null;
    }

    if (cachedAdminClient !== undefined) {
        return cachedAdminClient;
    }

    const schema = process.env.NEXT_PUBLIC_DB_SCHEMA?.trim() || 'public';

    cachedAdminClient = createClient(supabaseUrl, serviceRoleKey, {
        db: {
            schema,
        },
        auth: {
            persistSession: false,
            autoRefreshToken: false,
        },
    });

    return cachedAdminClient;
}
