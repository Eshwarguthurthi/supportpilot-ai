import {$, api, bubble, day, el, requireUser, rupees} from "./common.js";

const STARTERS = ["Where are my orders?", "I want a refund", "How long do I have to return something?"];
const REFUND = {pending: "refund in review", approved: "refund approved", payment_failed: "refund approved", refunded: "refunded", rejected: "refund declined", blocked: "refund not completed"};
let conversation = null, shown = 0, busy = false, waiting = false;

function render(view) {
  if (view.messages.length !== shown) {
    $("log").replaceChildren(...view.messages.map(bubble)); shown = view.messages.length;
    $("scroll").scrollTop = $("scroll").scrollHeight;
  }
  waiting = view.awaiting_approval.length > 0; controls();
}
function controls() {
  $("empty").hidden = shown !== 0 || busy; $("waiting").hidden = !waiting;
  $("send").disabled = $("text").disabled = busy || waiting; $("new").disabled = busy;
}
function open(id) {
  conversation = id; shown = 0; waiting = false; $("log").replaceChildren(); $("error").textContent = ""; showSide(false); controls();
}
function showSide(on) { $("side").classList.toggle("open", on); $("toggle").setAttribute("aria-expanded", on); }

async function side() {
  const [chats, orders] = await Promise.all([api("/conversations"), api("/orders")]);
  $("chats").replaceChildren(...(chats.length ? chats.map(c => {
    const b = el("button", {className: "row", onclick: async () => {
      if (busy) return;
      open(c.id);
      try { const v = await api("/conversations/" + c.id); if (conversation === c.id) render(v); } catch (e) { $("error").textContent = e.message; }
      side();
    }}, el("span", {className: "clip", textContent: c.title}));
    if (c.awaiting) b.append(el("span", {className: "tag", textContent: "in review"}));
    if (c.id === conversation) b.setAttribute("aria-current", "true");
    return b;
  }) : [el("p", {className: "muted", textContent: "No chats yet."})]));
  $("orders").replaceChildren(...orders.map(o => el("div", {className: "order"},
    el("div", {className: "top"}, el("span", {textContent: o.order_id}), el("span", {className: "muted", textContent: o.delivered_on ? `delivered ${day(o.delivered_on)}` : o.status})),
    ...o.items.map(i => el("div", {className: "muted", textContent: `${i.name}${i.quantity > 1 ? " × " + i.quantity : ""}, ${rupees(i.unit_price * i.quantity)}${i.refund_status ? ` (${REFUND[i.refund_status]})` : ""}`})),
    el("button", {className: "link", textContent: "Ask about this order", onclick: () => { if (busy) return; open(null); side(); $("text").value = `About ${o.order_id}: `; $("text").focus(); }}))));
}

async function send(text) {
  busy = true; $("error").textContent = ""; $("text").value = ""; controls();
  const mine = bubble({role: "customer", text}), typing = bubble({role: "assistant", text: "Looking into it…"});
  $("log").append(mine, typing); $("scroll").scrollTop = $("scroll").scrollHeight;
  try {
    conversation ??= (await api("/conversations", {})).conversation_id;
    const view = await api(`/conversations/${conversation}/messages`, {text});
    shown = -1; render(view);
  } catch (e) { typing.remove(); mine.remove(); $("text").value = text; $("error").textContent = e.message; }
  busy = false; controls(); $("text").focus(); side().catch(() => {});
}

await requireUser("/");
$("form").onsubmit = e => { e.preventDefault(); const t = $("text").value.trim(); if (t && !busy) send(t); };
$("new").onclick = () => { open(null); side(); $("text").focus(); };
$("toggle").onclick = () => showSide(!$("side").classList.contains("open"));
$("starters").append(...STARTERS.map(s => el("button", {textContent: s, onclick: () => send(s)})));
// Picks up refund decisions and replies from the support team.
setInterval(async () => {
  const id = conversation, before = shown;
  if (!id || busy || document.hidden) return;
  try { const v = await api("/conversations/" + id); if (id === conversation && !busy) { render(v); if (shown !== before) side(); } } catch {}
}, 4000);
const meta = await api("/meta");
if (meta.model === "demo") $("mode").textContent = "Demo model (simple phrasing only)";
await side();
