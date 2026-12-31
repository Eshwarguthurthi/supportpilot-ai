import {$, api, el} from "./common.js";

async function signIn(email, password) {
  $("error").textContent = ""; $("submit").disabled = true;
  try {
    const user = await api("/session", {email, password});
    location.href = user.role === "customer" ? "/" : "/staff";
  } catch (e) { $("error").textContent = e.message; $("submit").disabled = false; }
}
$("form").onsubmit = e => { e.preventDefault(); signIn($("email").value, $("password").value); };

const meta = await api("/meta");
if (meta.demo_accounts.length) {
  $("demo").hidden = false;
  $("accounts").append(...meta.demo_accounts.map(a => el("button", {onclick: () => signIn(a.email, meta.demo_password)},
    el("span", {textContent: a.name}), el("span", {className: "muted", textContent: a.role}))));
}
