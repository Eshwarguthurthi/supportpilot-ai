import {$, api, bubble, day, el, requireUser, rupees, when} from "./common.js";

const REASON = {changed_mind: "Changed their mind", damaged: "Arrived damaged", defective: "Not working", wrong_item: "Wrong item"};
const STATUS = {refunded: "paid", rejected: "rejected", blocked: "blocked by a limit"};
const TABS = ["queue", "history", "audit"];

const td = (text, className = "") => el("td", {textContent: text ?? "", className});
function table(target, heads, rows, empty) {
  if (!rows.length) return $(target).replaceChildren(el("p", {className: "muted", textContent: empty}));
  $(target).replaceChildren(el("div", {className: "scroll"}, el("table", {},
    ...(heads.length ? [el("thead", {}, el("tr", {}, ...heads.map(h => el("th", {textContent: h}))))] : []),
    el("tbody", {}, ...rows.map(r => el("tr", {}, ...r))))));
}
async function attempt(work) {
  $("error").textContent = "";
  try { await work(); } catch (e) { $("error").textContent = e.message; if (e.status === 409) await load().catch(() => {}); }
}
/** Run an action from a card with its buttons off, so a double click cannot send it twice. */
function action(label, className, work) {
  return el("button", {textContent: label, className, onclick: async e => {
    const buttons = e.target.closest(".card").querySelectorAll("button");
    buttons.forEach(b => b.disabled = true);
    await attempt(async () => { await work(); await load(); });
    buttons.forEach(b => b.disabled = false);
  }});
}
const viewChat = id => el("button", {textContent: "View chat", onclick: () => attempt(async () => {
  const v = await api("/staff/conversations/" + id);
  $("chat-log").replaceChildren(...v.messages.map(bubble)); $("chat").showModal();
})});

function refundCard(r) {
  const unpaid = r.status !== "pending";
  const note = el("input", {placeholder: "Note (optional)", maxLength: 500}); note.setAttribute("aria-label", "Note for " + r.id);
  const decide = approve => () => api(`/staff/refunds/${r.id}/decision`, {approve, note: note.value});
  return el("div", {className: "card"},
    el("div", {className: "top"}, el("span", {textContent: r.item_name + (r.quantity > 1 ? ` × ${r.quantity}` : "")}), el("span", {className: "amount", textContent: rupees(r.amount)})),
    el("div", {textContent: `${REASON[r.reason]}. Delivered ${day(r.delivered_on)}.`}),
    el("div", {className: "muted", textContent: `${r.customer_name}, ${r.order_id}, ${r.id}, requested ${when(r.requested_at)}`}),
    ...(unpaid ? [el("div", {className: "notice", textContent: `Approved by ${r.reviewer}, but the payment did not go through. Retrying will not pay twice.`})] : []),
    el("div", {className: "actions"}, ...(unpaid
      ? [viewChat(r.conversation_id), action("Retry payment", "primary", () => api(`/staff/refunds/${r.id}/retry-payment`, {}))]
      : [note, viewChat(r.conversation_id), action("Reject", "", decide(false)), action(`Approve ${rupees(r.amount)}`, "primary", decide(true))])));
}
function ticketCard(t) {
  const reply = el("textarea", {placeholder: "Reply to the customer", maxLength: 2000, rows: 2}); reply.setAttribute("aria-label", "Reply for " + t.id);
  return el("div", {className: "card"},
    el("div", {textContent: t.summary}),
    el("div", {className: "muted", textContent: `${t.customer_name}, ${t.id}, opened ${when(t.created_at)}`}),
    el("div", {className: "actions"}, reply, viewChat(t.conversation_id), action("Send and close", "primary", async () => {
      if (!reply.value.trim()) throw new Error("Write a reply before closing the ticket.");
      await api(`/staff/tickets/${t.id}/resolve`, {reply: reply.value});
    })));
}
const fill = (id, cards, empty) => $(id).replaceChildren(...(cards.length ? cards : [el("p", {className: "muted", textContent: empty})]));

async function load() {
  const [q, s, a] = await Promise.all([api("/staff/queue"), api("/staff/summary"), user.role === "admin" ? api("/staff/audit") : null]);
  const open = q.refunds.filter(r => !STATUS[r.status]), tickets = q.tickets.filter(t => !t.resolved_at);
  $("tab-queue").textContent = `To do (${open.length + tickets.length})`;
  fill("refunds", open.map(refundCard), "No refunds are waiting.");
  fill("tickets", tickets.map(ticketCard), "No open tickets.");
  table("summary", [], [["Chats", s.chats], ["Customer messages", s.messages], ["Refunds requested", s.refunds_requested],
    ["Refunds paid", `${s.refunds_paid} (${rupees(s.amount_paid)})`], ["Refunds rejected", s.refunds_rejected], ["Tickets opened", s.tickets_opened],
    ["Messages blocked by guardrails", s.messages_blocked], ["Instructions removed from order data", s.tool_outputs_cleaned]].map(([k, v]) => [td(k), td(v, "number")]));
  table("decided", ["Refund", "Item", "Amount", "Result", "Reviewer", "Note"], q.refunds.filter(r => STATUS[r.status]).map(r =>
    [td(r.id, "nowrap"), td(r.item_name), td(rupees(r.amount), "nowrap"), el("td", {}, el("span", {className: "tag " + r.status, textContent: STATUS[r.status]})), td(r.reviewer), td(r.note, "detail")]), "No decisions yet.");
  table("closed", ["Ticket", "Customer", "Summary", "Closed by"], q.tickets.filter(t => t.resolved_at).map(t =>
    [td(t.id, "nowrap"), td(t.customer_name, "nowrap"), td(t.summary, "detail"), td(t.resolved_by)]), "No closed tickets.");
  if (a) {
    $("chain").className = "tag " + (a.intact ? "ok" : "blocked");
    $("chain").textContent = a.intact ? "Hash chain intact" : `Chain broken at entry ${a.broken_at}`;
    table("entries", ["#", "Time", "Who", "Action", "Detail"], a.entries.map(e => [td(e.id), td(when(e.at), "nowrap"), td(e.actor), td(e.action.replaceAll("_", " "), "nowrap"), td(JSON.stringify(e.detail), "detail")]), "Nothing logged yet.");
  }
}
function show(tab) { for (const t of TABS) { $(t).hidden = t !== tab; $("tab-" + t).setAttribute("aria-selected", t === tab); } }

const user = await requireUser("/staff");
$("tab-audit").hidden = user.role !== "admin";
TABS.forEach(t => $("tab-" + t).onclick = () => show(t));
$("refresh").onclick = () => attempt(load);
$("close").onclick = () => $("chat").close();
show("queue");
await attempt(load);
