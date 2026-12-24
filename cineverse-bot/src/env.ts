export interface Env {
  // secrets (set in Cloudflare -> Settings -> Variables and Secrets, type "Secret")
  SUPABASE_SERVICE_ROLE_KEY: string;
  TELEGRAM_BOT_TOKEN: string;
  TELEGRAM_WEBHOOK_SECRET: string; // any long random string you invent
  SETUP_KEY: string;               // any long random string; protects /setup
  TMDB_READ_TOKEN: string;         // TMDB "API Read Access Token"
  GITHUB_WEBHOOK_SECRET?: string;  // same string you type in the GitHub webhook "Secret" box
  // plain variables
  SUPABASE_URL: string;            // https://xxxx.supabase.co
  SITE_URL: string;                // https://cineverse.hiotaku.in
  ADMIN_CHAT_IDS: string;          // your Telegram chat id(s), comma separated
  ALLOWED_DOMAINS?: string;        // extra domains allowed in comments
  BANNED_WORDS?: string;           // extra words, comma separated
  MIN_POPULARITY?: string;         // default 30
  MAX_RELEASES_PER_RUN?: string;   // default 5
  // --- v2 additions (all optional, defaults shown) ---
  MIN_RATING?: string;             // TMDB vote_average >= this for releases, default 0
  AUTO_MUTE_AT_STRIKES?: string;   // auto-mute at this many strikes, default 5 (0 = off)
  HEALTH_FAIL_THRESHOLD?: string;  // consecutive 5-min failures before alerting, default 2
  DIGEST_ENABLED?: string;         // daily digest on/off, default true ("false"/"0" = off)
  // --- v2.1 AI chat (all optional) ---
  AI?: { run(model: string, inputs: Record<string, unknown>): Promise<unknown> }; // Workers AI binding
  AI_PROVIDER?: string;            // "workers" | "openai" | "off" (auto-detected when unset)
  AI_MODEL?: string;               // Workers AI model id or OpenAI(-compatible) model name
  AI_API_KEY?: string;             // for OpenAI-compatible APIs (OpenAI, OpenRouter, Groq, Gemini-compatible…)
  AI_BASE_URL?: string;            // default https://api.openai.com/v1
  AI_SYSTEM_PROMPT?: string;       // override the assistant persona
  AI_PUBLIC?: string;              // "true" lets non-admins use /chat in private chat (rate-limited)
  AI_RATE_PER_HOUR?: string;       // public /chat messages per hour per chat, default 20
  TMDB_REGION?: string;            // watch-provider region for /providers, default IN
}

export const num = (v: string | undefined, d: number) => {
  const n = Number(v);
  return Number.isFinite(n) && v !== undefined && v !== '' ? n : d;
};

export const bool = (v: string | undefined, dflt: boolean): boolean => {
  if (v === undefined || v === '') return dflt;
  return !['0', 'false', 'no', 'off'].includes(v.trim().toLowerCase());
};

export const list = (v: string | undefined) =>
  (v ?? '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);

/** Names of required-but-missing env vars (values are never reported). */
export function missingRequired(env: Env): string[] {
  const required: [keyof Env, unknown][] = [
    ['SUPABASE_SERVICE_ROLE_KEY', env.SUPABASE_SERVICE_ROLE_KEY],
    ['TELEGRAM_BOT_TOKEN', env.TELEGRAM_BOT_TOKEN],
    ['TELEGRAM_WEBHOOK_SECRET', env.TELEGRAM_WEBHOOK_SECRET],
    ['SETUP_KEY', env.SETUP_KEY],
    ['TMDB_READ_TOKEN', env.TMDB_READ_TOKEN],
    ['SUPABASE_URL', env.SUPABASE_URL],
    ['SITE_URL', env.SITE_URL],
    ['ADMIN_CHAT_IDS', env.ADMIN_CHAT_IDS],
  ];
  return required.filter(([, v]) => !v || !String(v).trim()).map(([k]) => k);
}
