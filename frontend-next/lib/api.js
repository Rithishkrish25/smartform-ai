export const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
export async function api(path, opts = {}) {
  const token = typeof window !== "undefined" ? localStorage.getItem("sf_token") : "";
  const r = await fetch(API + path, { ...opts, headers: { "Content-Type": "application/json",
    ...(token ? { Authorization: "Bearer " + token } : {}), ...(opts.headers || {}) } });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.detail || "Error " + r.status);
  return d;
}
