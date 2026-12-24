/**
 * RaidR Pro Cloudflare Worker (raidr-api)
 *
 * Bindings required (Settings -> Bindings):
 *   - DB         (D1 database: raidr-licenses)
 *   - PRO_BUILDS (R2 bucket:   raidr-pro-builds)
 *
 * Secrets required (Settings -> Variables and Secrets):
 *   - RAZORPAY_KEY_ID
 *   - RAZORPAY_KEY_SECRET
 *   - DOWNLOAD_TOKEN_SECRET
 *
 * Optional Plaintext Variables:
 *   - RAZORPAY_CURRENCY        (default: "USD")
 *   - RAZORPAY_AMOUNT_SUBUNITS (default: "450")
 */

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...CORS_HEADERS },
  });
}

async function hmacSha256Hex(secret, message) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function generateLicenseKey() {
  const chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  const seg = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(4)))
      .map((n) => chars[n % chars.length])
      .join("");
  return `RAIDR-PRO-${seg()}-${seg()}`;
}

async function createDownloadToken(secret, r2Key, ttlSeconds = 300) {
  const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
  const payload = btoa(JSON.stringify({ key: r2Key, exp }));
  const sig = await hmacSha256Hex(secret, payload);
  return `${encodeURIComponent(payload)}.${sig}`;
}

async function verifyDownloadToken(secret, token) {
  const parts = String(token || "").split(".");
  if (parts.length !== 2) return null;
  const payload = decodeURIComponent(parts[0]);
  const expected = await hmacSha256Hex(secret, payload);
  if (expected !== parts[1]) return null;
  const data = JSON.parse(payload);
  if (!data.exp || data.exp < Math.floor(Date.now() / 1000)) return null;
  return data.key || null;
}

function isNewerVersion(remote, current) {
  const parse = (v) =>
    String(v || "0")
      .replace(/^v/i, "")
      .split(".")
      .map((p) => parseInt(p.replace(/\D/g, ""), 10) || 0);
  const a = parse(remote);
  const b = parse(current);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    if ((a[i] || 0) > (b[i] || 0)) return true;
    if ((a[i] || 0) < (b[i] || 0)) return false;
  }
  return false;
}

async function getLatestManifest(env, channel = "stable") {
  const obj = await env.PRO_BUILDS.get(`releases/${channel}/latest.json`);
  if (!obj) return null;
  return JSON.parse(await obj.text());
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    const url = new URL(request.url);

    // 1. POST /api/razorpay/create-order
    if (url.pathname === "/api/razorpay/create-order" && request.method === "POST") {
      const amount = parseInt(env.RAZORPAY_AMOUNT_SUBUNITS || "450", 10);
      const currency = (env.RAZORPAY_CURRENCY || "USD").toUpperCase();
      const receipt = `raidr_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      const auth = btoa(`${env.RAZORPAY_KEY_ID}:${env.RAZORPAY_KEY_SECRET}`);

      const res = await fetch("https://api.razorpay.com/v1/orders", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Basic ${auth}`,
        },
        body: JSON.stringify({ amount, currency, receipt }),
      });
      const data = await res.json();
      if (!res.ok) return json({ error: "Order creation failed", details: data }, res.status);

      return json({
        order_id: data.id,
        amount: data.amount,
        currency: data.currency,
        key_id: env.RAZORPAY_KEY_ID,
      });
    }

    // 2. POST /api/razorpay/verify-payment
    if (url.pathname === "/api/razorpay/verify-payment" && request.method === "POST") {
      const body = await request.json();
      const { razorpay_order_id, razorpay_payment_id, razorpay_signature, email = "" } = body || {};
      if (!razorpay_order_id || !razorpay_payment_id || !razorpay_signature) {
        return json({ verified: false, error: "Missing fields" }, 400);
      }

      const expected = await hmacSha256Hex(
        env.RAZORPAY_KEY_SECRET,
        `${razorpay_order_id}|${razorpay_payment_id}`
      );
      if (expected !== razorpay_signature) {
        return json({ verified: false, error: "Invalid signature" }, 400);
      }

      // Create or fetch existing license for this payment_id
      let existing = await env.DB.prepare("SELECT license_key FROM licenses WHERE payment_id = ?")
        .bind(razorpay_payment_id)
        .first();
      let licenseKey = existing ? existing.license_key : generateLicenseKey();

      if (!existing) {
        await env.DB.prepare(
          "INSERT INTO licenses (license_key, email, payment_id, status, channel, created_at) VALUES (?, ?, ?, 'active', 'stable', ?)"
        )
          .bind(licenseKey, email, razorpay_payment_id, new Date().toISOString())
          .run();
      }

      const manifest = await getLatestManifest(env, "stable");
      let downloadUrl = null;
      if (manifest && manifest.file) {
        const token = await createDownloadToken(env.DOWNLOAD_TOKEN_SECRET, manifest.file, 300);
        downloadUrl = `${url.origin}/api/download?token=${token}`;
      }

      return json({
        verified: true,
        payment_id: razorpay_payment_id,
        license_key: licenseKey,
        download_url: downloadUrl,
      });
    }

    // 3. POST /api/check-update (called by RaidR Pro .exe)
    if (url.pathname === "/api/check-update" && request.method === "POST") {
      const body = await request.json();
      const { license_key, hwid, current_version = "0.0.0" } = body || {};
      if (!license_key || !hwid) {
        return json({ update_available: false, error: "Missing license_key or hwid" }, 400);
      }

      const row = await env.DB.prepare("SELECT * FROM licenses WHERE license_key = ?")
        .bind(license_key.trim())
        .first();
      if (!row || row.status !== "active") {
        return json({ update_available: false, error: "Invalid or revoked license key" }, 403);
      }

      // Bind HWID on first launch, enforce on subsequent checks
      if (!row.hwid) {
        await env.DB.prepare("UPDATE licenses SET hwid = ? WHERE license_key = ?")
          .bind(hwid, license_key.trim())
          .run();
      } else if (row.hwid !== hwid) {
        return json({ update_available: false, error: "License is bound to another PC" }, 403);
      }

      const channel = row.channel || "stable";
      const manifest = await getLatestManifest(env, channel);
      if (!manifest || !manifest.version) {
        return json({ update_available: false });
      }

      if (!isNewerVersion(manifest.version, current_version)) {
        return json({ update_available: false, version: manifest.version });
      }

      const token = await createDownloadToken(env.DOWNLOAD_TOKEN_SECRET, manifest.file, 300);
      return json({
        update_available: true,
        version: manifest.version,
        sha256: manifest.sha256 || "",
        notes: manifest.notes || "",
        download_url: `${url.origin}/api/download?token=${token}`,
      });
    }

    // 4. GET /api/download?token=... (streams .exe from private R2)
    if (url.pathname === "/api/download" && request.method === "GET") {
      const token = url.searchParams.get("token");
      const r2Key = await verifyDownloadToken(env.DOWNLOAD_TOKEN_SECRET, token);
      if (!r2Key) {
        return new Response("Invalid or expired download link", { status: 403 });
      }

      const object = await env.PRO_BUILDS.get(r2Key);
      if (!object) {
        return new Response("File not found", { status: 404 });
      }

      const headers = new Headers(CORS_HEADERS);
      object.writeHttpMetadata(headers);
      headers.set("Content-Disposition", 'attachment; filename="RaidR_Pro.exe"');
      return new Response(object.body, { headers });
    }

    return new Response("RaidR API is running.", { status: 200, headers: CORS_HEADERS });
  },
};
