export const $ = id => document.getElementById(id);

export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

export async function api(path, body, method = body ? "POST" : "GET") {
  const r = await fetch("/api" + path, {
    method, headers: {"Content-Type": "application/json"}, body: body && JSON.stringify(body)});
  if (r.status === 401 && path !== "/session") { location.href = "/login"; return new Promise(() => {}); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(typeof data.detail === "string" ? data.detail : "Something went wrong. Please try again."), {status: r.status});
  return data;
}

export const rupees = paise => new Intl.NumberFormat("en-IN", {style: "currency", currency: "INR"}).format(paise / 100);
export const when = iso => new Date(iso).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
export const day = date => new Date(date + "T00:00").toLocaleDateString([], {dateStyle: "medium"});

export function bubble(m) {
  const node = el("div", {className: "msg " + m.role});
  if (m.author) node.append(el("div", {className: "author", textContent: `${m.author}, support team`}));
  node.append(el("div", {textContent: m.text}));
  return node;
}

/** Load the signed-in user, or go to sign-in. Sends people to the page for their role. */
export async function requireUser(page) {
  try {
    const user = await api("/session");
    const home = user.role === "customer" ? "/" : "/staff";
    if (home !== page) { location.href = home; return new Promise(() => {}); }
    $("who").textContent = user.name;
    $("signout").onclick = async () => { await api("/session", null, "DELETE"); location.href = "/login"; };
    return user;
  } catch { location.href = "/login"; return new Promise(() => {}); }
}
