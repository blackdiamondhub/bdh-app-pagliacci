/* Confirm page for an order the voice assistant read back: hold to confirm, or cancel. */
(() => {
  "use strict";
  const root = document.getElementById("pz-confirm");
  const hold = document.getElementById("pz-hold");
  if (!root || !hold) return;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let csrfToken = (document.querySelector("[name=csrfmiddlewaretoken]") || {}).value || "";

  async function post(body) {
    const send = () => fetch(root.dataset.placeUrl, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify(body),
    });
    let r = await send();
    // Django's CSRF rejection is an HTML 403 (ours are JSON): fetch a fresh token and retry once.
    if (r.status === 403 && !(r.headers.get("Content-Type") || "").includes("json")) {
      const t = await fetch(root.dataset.tokenUrl, { credentials: "same-origin" });
      if (t.ok) { csrfToken = (await t.json()).token; r = await send(); }
    }
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) throw new Error(data.error || "Something went wrong (" + r.status + ").");
    return data;
  }

  function finish(html) {
    $("pz-confirm-body").hidden = true;
    $("pz-result").innerHTML = html;
    $("pz-result").hidden = false;
  }

  function error(msg) {
    $("pz-cart-err").textContent = msg;
    $("pz-cart-err").hidden = false;
  }

  let busy = false, timer = null;
  const fill = $("pz-hold-fill");
  hold.addEventListener("pointerdown", (e) => {
    if (busy || timer) return;
    e.preventDefault();
    fill.classList.remove("go"); void fill.offsetWidth; fill.classList.add("go");
    $("pz-hold-text").textContent = "Keep holding…";
    timer = setTimeout(() => { timer = null; done(); }, 1500);
  });
  const cancelHold = () => {
    if (!timer) return;
    clearTimeout(timer); timer = null;
    fill.classList.remove("go");
    $("pz-hold-text").textContent = "Hold to confirm";
  };
  for (const ev of ["pointerup", "pointerleave", "pointercancel"]) hold.addEventListener(ev, cancelHold);
  hold.addEventListener("contextmenu", (e) => e.preventDefault());

  function done() {
    fill.classList.remove("go");
    $("pz-hold-text").textContent = "Hold to confirm";
    if (root.dataset.pin) askPin(); else place("");
  }

  function askPin() {
    let pin = "";
    const draw = () => {
      $("pz-sheet-in").innerHTML = `<div class="pz-h">Enter the ordering PIN</div><div class="pz-pin">${"•".repeat(pin.length) || "&nbsp;"}</div>
        <div class="pz-keys">${[1, 2, 3, 4, 5, 6, 7, 8, 9, "C", 0, "OK"].map((k) => `<button type="button" data-k="${k}">${k}</button>`).join("")}</div>
        <div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-k="X">Cancel</button></div>`;
    };
    $("pz-sheet").hidden = false;
    $("pz-sheet").onclick = (e) => {
      const b = e.target.closest("[data-k]");
      if (!b) return;
      const k = b.dataset.k;
      if (k === "X") { $("pz-sheet").hidden = true; return; }
      if (k === "OK") { $("pz-sheet").hidden = true; place(pin); return; }
      pin = k === "C" ? "" : (pin + k).slice(0, 12);
      draw();
    };
    draw();
  }

  async function place(pin) {
    busy = true;
    hold.disabled = true;
    $("pz-cancel").disabled = true;
    $("pz-hold-text").textContent = "Placing your order…";
    try {
      const r = await post({ pin });
      const eta = r.promise_label ? `${root.dataset.delivery ? "Arrives" : "Ready"} around ${esc(r.promise_label)}` : esc(r.message);
      finish(`<div class="pz-done"><i class="fa-solid fa-circle-check"></i>
        <div class="big">${r.status === "duplicate" ? "Already ordered" : "Order placed"}</div>
        <div>Order #${esc(r.order_id)}${r.nightly_id ? ` · ticket ${esc(r.nightly_id)}` : ""}</div>
        <div class="pz-note" style="margin-top:8px">${eta}</div></div>`);
    } catch (e) {
      error(e.message);
      hold.disabled = false;
      $("pz-cancel").disabled = false;
      $("pz-hold-text").textContent = "Hold to confirm";
    } finally {
      busy = false;
    }
  }

  $("pz-cancel").addEventListener("click", async () => {
    if (busy) return;
    try { await post({ cancel: true }); } catch (e) { /* nothing to cancel */ }
    finish('<i class="fa-solid fa-circle-xmark"></i>Cancelled. Nothing was ordered.');
  });
})();
