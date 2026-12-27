const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization",
};

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") return new Response(null, { headers: CORS });
    const url = new URL(request.url);

    // GET /deals?q=&source=&limit=150&offset=0
    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/deals")) {
      const q = (url.searchParams.get("q") || "").trim();
      const source = (url.searchParams.get("source") || "").trim();
      const limit = Math.min(250, Math.max(1, Number(url.searchParams.get("limit") || 150)));
      const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));

      const where = [];
      const params = [];
      if (source && source !== "All") { where.push("source = ?"); params.push(source); }
      if (q) { where.push("(title LIKE ? OR description LIKE ?)"); params.push(`%${q}%`, `%${q}%`); }

      const sql = `SELECT * FROM deals ${where.length ? "WHERE " + where.join(" AND ") : ""}
                   ORDER BY publishedAt DESC LIMIT ? OFFSET ?`;
      params.push(limit, offset);

      const { results } = await env.DB.prepare(sql).bind(...params).all();
      const countRow = await env.DB.prepare("SELECT COUNT(*) as total FROM deals").first();
      const deals = results.map(r => ({ ...r, isMarketplace: Boolean(r.isMarketplace) }));

      return Response.json({ updatedAt: new Date().toISOString(), count: countRow?.total || 0, deals }, { headers: CORS });
    }

    // POST /sync (called by your GitHub Action)
    if (request.method === "POST" && url.pathname === "/sync") {
      const auth = request.headers.get("Authorization") || "";
      if (!env.SYNC_KEY || auth !== `Bearer ${env.SYNC_KEY}`) {
        return Response.json({ error: "Unauthorized" }, { status: 401, headers: CORS });
      }
      const body = await request.json();
      const items = Array.isArray(body) ? body : (body.deals || []);
      const stmt = env.DB.prepare(`
        INSERT INTO deals (id, source, isMarketplace, category, title, description, price, originalPrice, code, condition, city, url, image, publishedAt)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(url) DO UPDATE SET price=excluded.price, image=excluded.image, publishedAt=excluded.publishedAt
      `);
      const batch = items.slice(0, 200).map(d =>
        stmt.bind(d.id, d.source, d.isMarketplace ? 1 : 0, d.category || "Deals", d.title, d.description || "",
                  d.price ?? null, d.originalPrice ?? null, d.code || "", d.condition || "", d.city || "",
                  d.url, d.image || "", d.publishedAt || new Date().toISOString())
      );
      if (batch.length) await env.DB.batch(batch);
      return Response.json({ saved: batch.length }, { headers: CORS });
    }

    return Response.json({ error: "Not found" }, { status: 404, headers: CORS });
  },
};
