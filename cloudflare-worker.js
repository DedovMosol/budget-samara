/**
 * Вставьте в дашборд Cloudflare: Workers → Edit code.
 * R2 binding name must be: BUDGET_BUCKET
 * Secret (Settings → Variables and Secrets): PUT_TOKEN
 */
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const key = url.pathname === "/" ? "budget-samara.json" : url.pathname.replace(/^\//, "");

    if (request.method === "GET" || request.method === "HEAD") {
      const obj = await env.BUDGET_BUCKET.get(key);
      if (!obj) return new Response("not found", { status: 404 });
      const headers = {
        "content-type": obj.httpMetadata?.contentType || "application/json; charset=utf-8",
        "cache-control": "public, max-age=300",
        "access-control-allow-origin": "*",
      };
      if (request.method === "HEAD") return new Response(null, { headers });
      return new Response(obj.body, { headers });
    }

    if (request.method === "PUT") {
      const auth = request.headers.get("authorization") || "";
      const expected = "Bearer " + (env.PUT_TOKEN || "");
      if (!env.PUT_TOKEN || auth !== expected) {
        return new Response("forbidden", { status: 403 });
      }
      await env.BUDGET_BUCKET.put(key, request.body, {
        httpMetadata: { contentType: "application/json; charset=utf-8" },
      });
      return new Response("ok", { status: 200 });
    }

    if (request.method === "OPTIONS") {
      return new Response(null, {
        headers: {
          "access-control-allow-origin": "*",
          "access-control-allow-methods": "GET, PUT, HEAD, OPTIONS",
          "access-control-allow-headers": "authorization, content-type",
        },
      });
    }

    return new Response("method not allowed", { status: 405 });
  },
};
