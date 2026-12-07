// Telegram Bot API relay for servers where api.telegram.org is blocked.
//
// 1. Cloudflare dashboard > Workers & Pages > Create > Worker, paste this file, Deploy.
// 2. Optional: Settings > Variables > add ALLOWED_BOT_IDS = "123456789" (the number before
//    the ":" in your token, comma separated) so nobody else can use your worker.
// 3. In /etc/tunnel-alert/config.ini set:  api_base = https://YOUR-WORKER.workers.dev
//    then: tunnel-alert test
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const m = url.pathname.match(/^\/bot(\d+):[^/]+\/[A-Za-z]+$/);
    if (!m) return new Response("ok\n");
    const allowed = (env.ALLOWED_BOT_IDS || "").split(",").map((s) => s.trim()).filter(Boolean);
    if (allowed.length && !allowed.includes(m[1])) return new Response("forbidden\n", { status: 403 });
    url.protocol = "https:";
    url.hostname = "api.telegram.org";
    url.port = "";
    return fetch(new Request(url, request));
  },
};
