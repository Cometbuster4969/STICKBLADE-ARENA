import { createClient } from "@supabase/supabase-js";

const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL || "";
const SUPABASE_ANON_KEY = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY || "";

// The anon key is public by design.  The service-role key never belongs in
// this browser module or in NEXT_PUBLIC_* configuration.
export const authConfigured = Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);

let client = null;

function getClient() {
  if (!authConfigured || typeof window === "undefined") return null;
  if (!client) {
    client = createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
      },
    });
  }
  return client;
}

export async function getAccessToken() {
  const supabase = getClient();
  if (!supabase) return null;
  try {
    const { data, error } = await supabase.auth.getSession();
    if (error) return null;
    return data.session?.access_token || null;
  } catch {
    // Free/scripted API calls must not become unusable because an optional
    // account session cannot be refreshed.  Paid calls will still require a
    // valid bearer token on the backend.
    return null;
  }
}

export async function signInWithGoogle() {
  const supabase = getClient();
  if (!supabase) {
    throw new Error("Google sign-in is not configured for this deployment.");
  }
  const { error } = await supabase.auth.signInWithOAuth({
    provider: "google",
    options: { redirectTo: `${window.location.origin}/account` },
  });
  if (error) throw error;
}

export async function signOut() {
  const supabase = getClient();
  if (!supabase) return;
  const { error } = await supabase.auth.signOut();
  if (error) throw error;
}

export function onAuthChange(callback) {
  const supabase = getClient();
  if (!supabase) return () => {};
  const { data } = supabase.auth.onAuthStateChange((_event, session) => {
    callback(Boolean(session?.access_token));
  });
  return () => data.subscription?.unsubscribe();
}
