/**
 * PolyCracker edge Worker (Cloudflare Workers + static assets).
 * Serves the built app and proxies /api/* and /ws to the API behind CloudFront,
 * adding the edge secret so the server can tell requests came through here.
 * Same origin for app, API and WebSocket: no CORS, no mixed content.
 */
export interface Env {
  ASSETS: Fetcher;
  API_ORIGIN: string; // https://<distribution>.cloudfront.net
  EDGE_SECRET: string; // wrangler secret
}

const HOP_BY_HOP = ["connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
  "transfer-encoding"];

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const isApi = url.pathname.startsWith("/api/") || url.pathname === "/ws";
    if (!isApi) return env.ASSETS.fetch(request);
    if (!env.API_ORIGIN || !env.EDGE_SECRET) {
      return Response.json({ detail: "PolyCracker API isn't connected yet. Run '1 · Set up server'." }, { status: 503 });
    }
    const target = new URL(url.pathname + url.search, env.API_ORIGIN);
    const headers = new Headers(request.headers);
    for (const h of HOP_BY_HOP) if (h !== "connection" || request.headers.get("upgrade") === null) headers.delete(h);
    headers.set("x-ticklock-edge", env.EDGE_SECRET);
    headers.set("x-forwarded-host", url.host);
    headers.set("x-forwarded-proto", "https");
    const ip = request.headers.get("cf-connecting-ip");
    if (ip) headers.set("x-forwarded-for", ip);
    const init: RequestInit = { method: request.method, headers, redirect: "manual" };
    if (!["GET", "HEAD"].includes(request.method)) init.body = request.body;
    try {
      const resp = await fetch(target.toString(), init);
      if (resp.status === 101) return resp; // WebSocket upgrade passes straight through
      const out = new Response(resp.body, resp);
      out.headers.set("cache-control", "no-store");
      return out;
    } catch {
      return Response.json({ detail: "The PolyCracker server didn't answer. Check '5 · Health check'." }, { status: 502 });
    }
  },
} satisfies ExportedHandler<Env>;
