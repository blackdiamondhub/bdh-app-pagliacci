/* Pagliacci ordering screen: menu, whole / half & half builder, cart and checkout.
   The cart lives in localStorage so a reload keeps it; prices always come from the server. */
(() => {
  "use strict";
  const root = document.getElementById("pz");
  if (!root) return;
  const $ = (id) => document.getElementById(id);
  const NONE = 0, NORMAL = 1, EXTRA = 2;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) => (v == null || isNaN(v) ? "" : "$" + Number(v).toFixed(2));
  let csrfToken = (document.querySelector("[name=csrfmiddlewaretoken]") || {}).value || "";

  // Django's CSRF rejection is an HTML 403; our own 403s (wrong PIN) are JSON.
  const csrfRejected = (r) => r.status === 403 && !(r.headers.get("Content-Type") || "").includes("json");

  async function api(url, body) {
    const send = () => {
      const opts = { credentials: "same-origin", headers: { Accept: "application/json" } };
      if (body !== undefined) {
        opts.method = "POST";
        opts.headers["Content-Type"] = "application/json";
        opts.headers["X-CSRFToken"] = csrfToken;
        opts.body = JSON.stringify(body);
      }
      return fetch(url, opts);
    };
    let r = await send();
    if (body !== undefined && csrfRejected(r)) {
      // The session (and its CSRF token) moved on since the page loaded: get a fresh one, retry once.
      const t = await fetch(root.dataset.tokenUrl, { credentials: "same-origin" });
      if (t.ok) { csrfToken = (await t.json()).token; r = await send(); }
    }
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) throw new Error(data.error || "Something went wrong (" + r.status + ").");
    return data;
  }

  let toastTimer = null;
  function toast(msg) {
    const t = $("pz-toast");
    t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 4000);
  }

  // ---- state ----------------------------------------------------------------
  let M = null;              // menu payload
  const items = {};          // "cat:id" -> item view
  let tab = "pizza";
  let cart = load("pz-cart", []);          // [{line, desc?, price?}]
  const order = Object.assign({ delivery: true, building: null, slot: null, slotLabel: "ASAP", tip: null, card: null },
    load("pz-order", {}));
  let quoteData = null, quoteSeq = 0;
  let B = null;              // builder state

  function load(key, dflt) { try { return JSON.parse(localStorage.getItem(key)) || dflt; } catch (e) { return dflt; } }
  function save() {
    localStorage.setItem("pz-cart", JSON.stringify(cart.map((c) => ({ line: c.line }))));
    localStorage.setItem("pz-order", JSON.stringify({ delivery: order.delivery, building: order.building, card: order.card, tip: order.tip }));
  }
  const item = (cat, id) => items[cat + ":" + id];
  const catOf = (id) => M.cats[String(id)];
  const topping = (cat, tid) => (catOf(cat).toppings || []).find((t) => t.id === Number(tid));

  // ---- views ----------------------------------------------------------------
  function show(view) {
    for (const v of ["menu", "builder", "cart"]) $("pz-" + v).hidden = v !== view;
    if (view === "cart") refreshQuote();
  }

  function cartBadge() {
    const n = cart.reduce((a, c) => a + (c.line.qty || 1), 0);
    const total = cart.reduce((a, c) => a + (c.price || 0), 0);
    $("pz-cart-text").textContent = n ? `${n} · ${money(total)}` : "Cart";
  }

  function howText() {
    const parts = [order.delivery ? "Delivery" : "Pickup"];
    if (order.delivery && M) {
      const b = account().buildings.find((x) => x.id === order.building);
      if (b) parts.push(b.name || b.label);
    }
    parts.push(order.slotLabel || "ASAP");
    $("pz-how-text").textContent = parts.join(" · ");
    root.querySelector("#pz-how i").className = "fa-solid " + (order.delivery ? "fa-car-side" : "fa-store");
  }
  const account = () => (M && M.account) || { buildings: [], cards: [], tip: 20, pin_required: false };

  // ---- menu -----------------------------------------------------------------
  async function start() {
    try {
      M = await api(root.dataset.menuUrl);
    } catch (e) {
      $("pz-grid").innerHTML = `<div class="pz-empty">${esc(e.message)}</div>`;
      return;
    }
    for (const t of M.tabs) for (const s of t.sections) for (const it of s.items) items[it.cat + ":" + it.id] = it;
    const acct = account();
    if (order.tip == null) order.tip = acct.tip;
    if (!acct.buildings.some((b) => b.id === order.building)) {
      const b = acct.buildings.find((x) => x.primary && x.allow) || acct.buildings.find((x) => x.allow);
      order.building = b ? b.id : null;
      if (!b) order.delivery = false;
    }
    if (!acct.cards.some((c) => c.id === order.card && c.usable)) {
      const c = acct.cards.find((x) => x.primary && x.usable) || acct.cards.find((x) => x.usable);
      order.card = c ? c.id : null;
    }
    // Drop saved lines the menu no longer has.
    cart = cart.filter((c) => c.line && c.line.halves && c.line.halves.every((h) => item(c.line.cat, h.item)));
    if (!M.tabs.some((t) => t.key === tab)) tab = M.tabs.length ? M.tabs[0].key : "";
    howText();
    renderTabs();
    renderGrid();
    if (cart.length) refreshQuote(); else cartBadge();
  }

  function renderTabs() {
    const html = M.tabs.map((t) => `<button type="button" class="pz-tab ${t.key === tab ? "on" : ""}" data-tab="${t.key}">${esc(t.label)}</button>`);
    html.push('<div class="pz-sp"></div>');
    if (M.reorder) html.push('<button type="button" class="pz-tab short" data-act="reorder"><i class="fa-solid fa-rotate-left"></i>Reorder</button>');
    if (M.pizza_cat) html.push('<button type="button" class="pz-tab short" data-act="half">&#9680; Build half &amp; half</button>');
    $("pz-tabs").innerHTML = html.join("");
  }

  function card(it, kind) {
    const badge = it.seasonal ? '<span class="pz-badge">SEASONAL</span>' : kind === "fav" ? '<span class="pz-badge fav">FAVOURITE</span>' : "";
    const veg = it.vegan ? '<span class="pz-veg">VEGAN</span>' : it.veg ? '<span class="pz-veg">VEG</span>' : "";
    const img = it.img || it.thumb;
    const pic = img ? `<img src="${esc(img)}" alt="" loading="lazy">` : '<div class="pz-noimg"></div>';
    const from = it.from != null ? `<div class="p">${it.sizes.length > 1 ? "from " : ""}${money(it.from)}</div>` : "";
    const desc = it.desc ? `<div class="d">${esc(it.desc)}</div>` : "";
    return `<button type="button" class="pz-it" data-cat="${it.cat}" data-id="${it.id}">${badge}${veg}${pic}<div class="n">${esc(it.name)}</div>${desc}${from}</button>`;
  }

  function renderGrid() {
    const t = M.tabs.find((x) => x.key === tab);
    if (!t) { $("pz-grid").innerHTML = '<div class="pz-empty">Nothing to order here right now.</div>'; return; }
    $("pz-grid").innerHTML = t.sections.map((s) =>
      `<div class="pz-sec">${esc(s.title)}</div><div class="pz-grid">${s.items.map((it) => card(it, s.kind)).join("")}</div>`).join("");
    $("pz-grid").scrollTop = 0;
    fitDescs();
  }

  // line-clamp cuts mid-word ("sea sal..."); drop whole words until two lines fit instead.
  function fitDescs() {
    for (const d of $("pz-grid").querySelectorAll(".pz-it .d")) {
      const full = d.dataset.full || (d.dataset.full = d.textContent);
      d.classList.add("fit");
      d.textContent = full;
      if (d.scrollHeight > d.clientHeight + 1) {
        const words = full.split(/\s+/);
        let lo = 0, hi = words.length;
        while (lo < hi) {
          const mid = (lo + hi + 1) >> 1;
          d.textContent = words.slice(0, mid).join(" ").replace(/[\s,;:.\u00b7-]+$/, "") + "\u2026";
          if (d.scrollHeight > d.clientHeight + 1) hi = mid - 1; else lo = mid;
        }
        d.textContent = words.slice(0, lo).join(" ").replace(/[\s,;:.\u00b7-]+$/, "") + "\u2026";
      }
      d.classList.remove("fit");
    }
  }
  let fitTimer;
  window.addEventListener("resize", () => { clearTimeout(fitTimer); fitTimer = setTimeout(fitDescs, 150); });
  if (document.fonts) document.fonts.ready.then(() => fitDescs());

  $("pz-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.tab) { tab = b.dataset.tab; renderTabs(); renderGrid(); return; }
    if (b.dataset.act === "half") openBuilder(defaultHalves(), { half: true });
    if (b.dataset.act === "reorder") openReorder();
  });

  $("pz-grid").addEventListener("click", (e) => {
    const b = e.target.closest(".pz-it");
    if (!b) return;
    const it = item(b.dataset.cat, b.dataset.id);
    if (it.pizza) openBuilder({ cat: it.cat, size: it.default_size, qty: 1, mods: [], halves: [{ item: it.id, toppings: {} }] });
    else openItem({ cat: it.cat, size: it.default_size, qty: 1, mods: [], halves: [{ item: it.id, toppings: {} }] });
  });

  function defaultHalves() {
    const pizzas = Object.values(items).filter((i) => i.cat === M.pizza_cat);
    const favs = ((M.reorder && M.reorder.favourites) || []).flatMap((f) => f.cart.halves.map((h) => h.item));
    const picks = [...new Set(favs)].filter((id) => item(M.pizza_cat, id));
    const a = picks[0] || (pizzas[0] && pizzas[0].id);
    const b = picks[1] || (pizzas.find((p) => p.id !== a) || {}).id || a;
    const size = (item(M.pizza_cat, a) || {}).default_size;
    return { cat: M.pizza_cat, size, qty: 1, mods: [], halves: [{ item: a, toppings: {} }, { item: b, toppings: {} }] };
  }

  // ---- the pizza builder ------------------------------------------------------
  function openBuilder(line, opts = {}) {
    line = JSON.parse(JSON.stringify(line));
    if (opts.half && line.halves.length === 1) line.halves.push({ item: line.halves[0].item, toppings: {} });
    B = { line, sel: line.halves.length === 2 ? 1 : 0, edit: opts.edit == null ? null : opts.edit, prices: {}, saved: null };
    show("builder");
    renderBuilder();
    priceBuilder();
  }

  function half() { return B.line.halves[B.sel]; }

  function renderBuilder() {
    const line = B.line, cat = catOf(line.cat), split = line.halves.length === 2;
    root.querySelectorAll("#pz-mode button").forEach((b) => b.classList.toggle("on", (b.dataset.mode === "half") === split));
    $("pz-pie-tools").style.visibility = split ? "visible" : "hidden";
    $("pz-copy-text").textContent = B.sel === 0 ? "Copy left to right" : "Copy right to left";
    // the pie
    const pic = (h) => { const it = item(line.cat, h.item); return esc(it.thumb || it.img); };
    let pie;
    if (split) {
      const lab = (h, side, i) => {
        const it = item(line.cat, h.item), ch = changesText(line.cat, h);
        return `<div class="pz-lab ${side} ${B.sel === i ? "sel" : ""}">${esc(it.name)}${ch ? `<small>${esc(ch)}</small>` : ""}</div>`;
      };
      pie = `<div class="pz-half l ${B.sel === 0 ? "" : "dim"}"><img src="${pic(line.halves[0])}" alt=""></div>
        <div class="pz-half r ${B.sel === 1 ? "" : "dim"}"><img src="${pic(line.halves[1])}" alt=""></div>
        <div class="pz-ring"></div><div class="pz-cut"></div><div class="pz-hl ${B.sel === 0 ? "l" : "r"}"></div>
        ${lab(line.halves[0], "l", 0)}${lab(line.halves[1], "r", 1)}
        <button type="button" class="pz-tap l" data-sel="0" aria-label="Left half"></button>
        <button type="button" class="pz-tap r" data-sel="1" aria-label="Right half"></button>`;
    } else {
      pie = `<div class="pz-half"><img src="${pic(line.halves[0])}" alt=""></div><div class="pz-ring"></div>`;
    }
    $("pz-pie").innerHTML = pie;
    renderSizes();
    // the selected half's pie and toppings
    const h = half(), it = item(line.cat, h.item);
    const which = split ? (B.sel === 0 ? "Left half" : "Right half") : "Your pizza";
    const pizzas = M.tabs.find((t) => t.key === "pizza").sections.flatMap((s) => s.items);
    const recipe = new Set(it.recipe);
    const chipsOn = it.recipe.map((tid) => {
      const t = topping(line.cat, tid);
      if (!t) return "";
      const lvl = h.toppings[tid];
      const cls = lvl === NONE ? "x" : lvl === EXTRA ? "ex" : "in";
      return `<button type="button" class="pz-chip ${cls}" data-top="${tid}">${lvl === EXTRA ? "Extra " : ""}${esc(t.name)}</button>`;
    });
    for (const [tid, lvl] of Object.entries(h.toppings)) {
      if (recipe.has(Number(tid)) || lvl === NONE) continue;
      const t = topping(line.cat, tid);
      if (t) chipsOn.push(`<button type="button" class="pz-chip ${lvl === EXTRA ? "ex" : "add"}" data-top="${tid}">+ ${lvl === EXTRA ? "Extra " : ""}${esc(t.name)}</button>`);
    }
    const adds = cat.toppings.filter((t) => !recipe.has(t.id)).map((t) => {
      const lvl = h.toppings[t.id];
      const cls = lvl === EXTRA ? "ex" : lvl === NORMAL ? "add" : "";
      return `<button type="button" class="pz-chip ${cls}" data-top="${t.id}">${lvl ? "&#10003; " : ""}${lvl === EXTRA ? "Extra " : ""}${esc(t.name)}</button>`;
    });
    const mods = cat.mods.map((m) => `<button type="button" class="pz-chip ${line.mods.includes(m.id) ? "ex" : ""}" data-mod="${m.id}">${esc(m.name)}</button>`);
    $("pz-right").innerHTML = `
      <div class="pz-h">${which}: <span>${esc(it.name)}</span></div>
      <div class="pz-picker">${pizzas.map((p) => `<button type="button" class="pz-pk ${p.id === h.item ? "on" : ""}" data-pick="${p.id}"><img src="${esc(p.thumb || p.img)}" alt="" loading="lazy"><div>${esc(p.name)}</div></button>`).join("")}</div>
      <div class="pz-h s">On ${split ? "this half" : "this pizza"} <em>tap to remove · tap again for extra</em></div>
      <div class="pz-chips">${chipsOn.join("") || '<span class="pz-note">Nothing yet - add toppings below.</span>'}</div>
      <div class="pz-h s">Add to ${split ? "this half" : "this pizza"} <em>tap to add · tap again for extra</em></div>
      <div class="pz-chips">${adds.join("")}</div>
      ${mods.length ? `<div class="pz-h s">How it's made <em>whole pizza</em></div><div class="pz-chips">${mods.join("")}</div>` : ""}`;
    renderFoot();
  }

  function renderSizes() {
    const line = B.line, cat = catOf(line.cat);
    const allowed = line.halves.map((h) => item(line.cat, h.item).sizes.map((s) => s.id));
    const sizes = cat.sizes.filter((s) => allowed.every((a) => a.includes(s.id)));
    $("pz-sizes").innerHTML = sizes.map((s) =>
      `<button type="button" class="pz-sz ${s.id === line.size ? "on" : ""}" data-size="${s.id}">${esc(s.name)}<small>${money(B.prices[s.id])}</small></button>`).join("");
  }

  function changesText(cat, h) {
    const parts = [];
    const entries = Object.entries(h.toppings).sort((a, b) => (a[1] === NONE) - (b[1] === NONE));
    for (const [tid, lvl] of entries) {
      const t = topping(cat, tid);
      if (!t) continue;
      const n = t.name.toLowerCase();
      parts.push(lvl === NONE ? "no " + n : lvl === EXTRA ? "extra " + n : "+ " + n);
    }
    return parts.join(", ");
  }

  function lineSummary(line) {
    const cat = catOf(line.cat), size = (cat.sizes.find((s) => s.id === line.size) || {}).name || "";
    const piece = (h) => { const ch = changesText(line.cat, h); return `${esc(item(line.cat, h.item).name)}${ch ? " " + esc(ch) : ""}`; };
    const mods = cat.mods.filter((m) => line.mods.includes(m.id)).map((m) => esc(m.name.toLowerCase()));
    const body = line.halves.length === 2
      ? `<b>L</b> ${piece(line.halves[0])} · <b>R</b> ${piece(line.halves[1])}`
      : piece(line.halves[0]);
    return [esc(size), body, ...mods].filter(Boolean).join(" · ");
  }

  function renderFoot() {
    $("pz-sum").innerHTML = lineSummary(B.line);
    $("pz-qty").textContent = B.line.qty;
    const p = B.prices[B.line.size];
    $("pz-add").textContent = (B.edit != null ? "Update" : "Add") + (p != null ? " · " + money(p * B.line.qty) : "");
    $("pz-add").disabled = B.pricing && p == null;
  }

  let priceTimer = null;
  function priceBuilder() {
    B.pricing = true;
    const key = JSON.stringify({ ...B.line, qty: 1, size: null });
    if (B.priceKey === key) { B.pricing = false; renderSizes(); renderFoot(); return; }
    B.prices = {};
    renderSizes(); renderFoot();
    clearTimeout(priceTimer);
    priceTimer = setTimeout(async () => {
      const mine = B;
      try {
        const r = await api(root.dataset.priceUrl, { line: { ...B.line, qty: 1 } });
        if (mine !== B) return;
        B.prices = Object.fromEntries(Object.entries(r.sizes).map(([k, v]) => [Number(k), v]));
        B.priceKey = key;
      } catch (e) {
        if (mine === B) toast(e.message);
      }
      if (mine !== B) return;
      B.pricing = false;
      renderSizes(); renderFoot();
    }, 250);
  }

  function cycle(lvl, inRecipe, double) {
    if (inRecipe) {             // normal -> none -> extra -> normal
      if (lvl === undefined) return NONE;
      if (lvl === NONE) return double ? EXTRA : undefined;
      return undefined;
    }
    if (lvl === undefined) return NORMAL;  // none -> add -> extra -> none
    if (lvl === NORMAL && double) return EXTRA;
    return undefined;
  }

  $("pz-right").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || !B) return;
    const h = half();
    if (b.dataset.pick) {
      const it = item(B.line.cat, b.dataset.pick);
      h.item = it.id; h.toppings = {};
      if (!it.sizes.some((s) => s.id === B.line.size)) B.line.size = it.default_size;
    } else if (b.dataset.top) {
      const tid = Number(b.dataset.top), t = topping(B.line.cat, tid);
      const inRecipe = item(B.line.cat, h.item).recipe.includes(tid);
      const next = cycle(h.toppings[tid], inRecipe, t && t.double);
      if (next === undefined) delete h.toppings[tid]; else h.toppings[tid] = next;
    } else if (b.dataset.mod) {
      const id = Number(b.dataset.mod);
      B.line.mods = B.line.mods.includes(id) ? B.line.mods.filter((m) => m !== id) : [...B.line.mods, id];
    } else return;
    const scroll = $("pz-right").scrollTop;
    renderBuilder();
    $("pz-right").scrollTop = scroll;
    priceBuilder();
  });

  $("pz-pie").addEventListener("click", (e) => {
    const b = e.target.closest("[data-sel]");
    if (!b) return;
    B.sel = Number(b.dataset.sel);
    renderBuilder();
  });
  $("pz-sizes").addEventListener("click", (e) => {
    const b = e.target.closest("[data-size]");
    if (!b) return;
    B.line.size = Number(b.dataset.size);
    renderSizes(); renderFoot();
  });
  $("pz-mode").addEventListener("click", (e) => {
    const b = e.target.closest("[data-mode]");
    if (!b || !B) return;
    const l = B.line;
    if (b.dataset.mode === "half" && l.halves.length === 1) {
      l.halves.push(JSON.parse(JSON.stringify(l.halves[0])));
      B.sel = 1;
    } else if (b.dataset.mode === "whole" && l.halves.length === 2) {
      l.halves = [l.halves[B.sel]];
      B.sel = 0;
    } else return;
    renderBuilder(); priceBuilder();
  });
  $("pz-swap").addEventListener("click", () => {
    if (B.line.halves.length !== 2) return;
    B.line.halves.reverse(); B.sel = 1 - B.sel;
    renderBuilder(); priceBuilder();
  });
  $("pz-copy").addEventListener("click", () => {
    if (B.line.halves.length !== 2) return;
    B.line.halves[1 - B.sel] = JSON.parse(JSON.stringify(B.line.halves[B.sel]));
    renderBuilder(); priceBuilder();
  });
  document.querySelector(".pz-foot .pz-qty").addEventListener("click", (e) => {
    const b = e.target.closest("[data-q]");
    if (!b) return;
    B.line.qty = Math.max(1, Math.min(25, B.line.qty + Number(b.dataset.q)));
    renderFoot();
  });
  $("pz-back").addEventListener("click", () => { B = null; show("menu"); });
  $("pz-add").addEventListener("click", () => {
    addLine(B.line, B.edit);
    const edited = B.edit != null;
    B = null;
    show(edited ? "cart" : "menu");
    if (!edited) toast("Added to your order.");
  });

  function addLine(line, edit) {
    line = JSON.parse(JSON.stringify(line));
    if (edit != null && cart[edit]) {
      cart[edit] = { line };
    } else {
      const same = cart.find((c) => samePie(c.line, line));
      if (same) same.line.qty = Math.min(25, same.line.qty + line.qty);
      else cart.push({ line });
    }
    quoteData = null;
    save();
    refreshQuote();
  }
  function samePie(a, b) {
    const strip = (l) => JSON.stringify({ ...l, qty: 0, mods: [...l.mods].sort() });
    return strip(a) === strip(b);
  }

  // ---- simple items (salads, sides, drinks...) -------------------------------
  function openItem(line, edit = null) {
    line = JSON.parse(JSON.stringify(line));
    const S = { line, edit, prices: {} };
    const draw = () => {
      const it = item(line.cat, line.halves[0].item), cat = catOf(line.cat);
      const h = line.halves[0], recipe = new Set(it.recipe);
      const sizes = it.sizes.length > 1 ? `<div class="pz-h s">Size</div><div class="pz-chips">${it.sizes.map((s) =>
        `<button type="button" class="pz-chip ${s.id === line.size ? "ex" : ""}" data-size="${s.id}">${esc(s.name)} ${money(S.prices[s.id] != null ? S.prices[s.id] : s.price)}</button>`).join("")}</div>` : "";
      const tops = it.toppings ? `<div class="pz-h s">Toppings <em>tap to remove or add</em></div><div class="pz-chips">${cat.toppings.map((t) => {
        const lvl = h.toppings[t.id], on = recipe.has(t.id) ? lvl !== NONE : lvl !== undefined && lvl !== NONE;
        const cls = recipe.has(t.id) ? (on ? "in" : "x") : on ? "add" : "";
        return `<button type="button" class="pz-chip ${cls}" data-top="${t.id}">${esc(t.name)}</button>`;
      }).join("")}</div>` : "";
      const mods = cat.mods.length ? `<div class="pz-h s">Options</div><div class="pz-chips">${cat.mods.map((m) =>
        `<button type="button" class="pz-chip ${line.mods.includes(m.id) ? "ex" : ""}" data-mod="${m.id}">${esc(m.name)}</button>`).join("")}</div>` : "";
      const p = S.prices[line.size];
      sheet(`<div class="pz-sheet-top">${it.img || it.thumb ? `<img src="${esc(it.img || it.thumb)}" alt="">` : ""}
          <div><div class="pz-h">${esc(it.name)}</div><p>${esc(it.desc)}</p>${it.age ? '<p><i class="fa-solid fa-id-card"></i>21+ - ID checked at the door.</p>' : ""}</div></div>
        ${sizes}${tops}${mods}
        <div class="pz-sheet-acts"><div class="pz-qty"><button type="button" data-q="-1">&minus;</button><span>${line.qty}</span><button type="button" data-q="1">+</button></div>
          <div class="pz-sp"></div><button type="button" class="pz-ghost" data-close>Cancel</button>
          <button type="button" class="pz-big" data-add ${p == null ? "disabled" : ""}>${edit != null ? "Update" : "Add"}${p != null ? " · " + money(p * line.qty) : ""}</button></div>`, (b) => {
        if (b.dataset.size) line.size = Number(b.dataset.size);
        else if (b.dataset.q) line.qty = Math.max(1, Math.min(25, line.qty + Number(b.dataset.q)));
        else if (b.dataset.mod) { const id = Number(b.dataset.mod); line.mods = line.mods.includes(id) ? line.mods.filter((m) => m !== id) : [...line.mods, id]; }
        else if (b.dataset.top) {
          const tid = Number(b.dataset.top);
          if (recipe.has(tid)) { if (h.toppings[tid] === NONE) delete h.toppings[tid]; else h.toppings[tid] = NONE; }
          else if (h.toppings[tid]) delete h.toppings[tid]; else h.toppings[tid] = NORMAL;
        } else if (b.dataset.add !== undefined) {
          closeSheet(); addLine(line, edit);
          if (edit == null) toast("Added to your order.");
          return;
        } else return;
        draw();
        if (!b.dataset.q && !b.dataset.size) price();
      });
    };
    const price = async () => {
      try {
        const r = await api(root.dataset.priceUrl, { line: { ...line, qty: 1 } });
        S.prices = Object.fromEntries(Object.entries(r.sizes).map(([k, v]) => [Number(k), v]));
      } catch (e) { toast(e.message); }
      if (!$("pz-sheet").hidden) draw();
    };
    draw();
    price();
  }

  // ---- sheets ---------------------------------------------------------------
  let sheetHandler = null;
  function sheet(html, onClick) {
    $("pz-sheet-in").innerHTML = html;
    $("pz-sheet").hidden = false;
    sheetHandler = onClick || null;
  }
  function closeSheet() { $("pz-sheet").hidden = true; sheetHandler = null; }
  $("pz-sheet").addEventListener("click", (e) => {
    if (e.target === $("pz-sheet")) { closeSheet(); return; }
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.close !== undefined) { closeSheet(); return; }
    if (sheetHandler) sheetHandler(b);
  });

  function openReorder() {
    const r = M.reorder;
    const lines = r.lines.map((d) => `<div class="pz-ln">${mini(d)}<div class="t"><b>${d.qty > 1 ? d.qty + " × " : ""}${esc(d.size)} ${esc(d.title)}</b>${halvesText(d)}</div></div>`).join("");
    const favs = (r.favourites || []).map((f, i) => `<button type="button" class="pz-row" data-fav="${i}"><div><div class="pz-v">${esc(f.name)}</div><div class="pz-k">ordered ${f.count} times</div></div><span>Add</span></button>`).join("");
    sheet(`<div class="pz-h">Last order <em>${esc(r.label)}${r.complete ? "" : " · some items are no longer on the menu"}</em></div>
      ${lines}
      <div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-close>Cancel</button><button type="button" class="pz-big" data-again>Add it all again</button></div>
      ${favs ? `<div class="pz-h s" style="margin-top:16px">Your favourites</div><div class="pz-opts">${favs}</div>` : ""}`, (b) => {
      if (b.dataset.again !== undefined) { r.cart.forEach((l) => addLine(l, null)); closeSheet(); show("cart"); }
      else if (b.dataset.fav) { addLine(r.favourites[Number(b.dataset.fav)].cart, null); closeSheet(); toast("Added to your order."); }
    });
  }

  // ---- cart -----------------------------------------------------------------
  function mini(d) {
    if (d.split) {
      return `<div class="pz-mini"><div class="pz-half l"><img src="${esc(d.halves[0].image || d.halves[0].photo)}" alt=""></div><div class="pz-half r"><img src="${esc(d.halves[1].image || d.halves[1].photo)}" alt=""></div><div class="pz-cut"></div></div>`;
    }
    const h = d.halves[0];
    return `<div class="pz-mini ${d.pizza ? "" : "flat"}"><div class="pz-half"><img src="${esc(h.image || h.photo)}" alt=""></div></div>`;
  }
  function halvesText(d) {
    if (d.split) return d.halves.map((h, i) => `<div>${i ? "&#9681;" : "&#9680;"} ${esc(h.name)}${h.changes ? " · " + esc(h.changes) : ""}</div>`).join("");
    const extra = d.halves[0].changes || (d.pizza ? "as is" : "");
    return `<div>${[d.halves[0].veg && d.pizza ? "Veg" : "", esc(extra)].filter(Boolean).join(" · ")}</div>`;
  }

  function renderCart() {
    const box = $("pz-lines");
    if (!cart.length) {
      box.innerHTML = '<div class="pz-empty">Your order is empty.<br>Pick something from the menu.</div>';
    } else {
      box.innerHTML = cart.map((c, i) => {
        const d = c.desc;
        if (!d) return `<div class="pz-ln"><div class="t"><b>Checking&hellip;</b></div></div>`;
        return `<div class="pz-ln">${mini(d)}<div class="t"><b>${d.split ? esc(d.size) + " Half &amp; half" : esc(d.size && d.size !== "Each" ? d.size + " " : "") + esc(d.title)}</b>${halvesText(d)}${d.line.mods.length ? `<div>${esc(catOf(d.line.cat).mods.filter((m) => d.line.mods.includes(m.id)).map((m) => m.name).join(", "))}</div>` : ""}</div>
          <button type="button" class="pz-edit" data-edit="${i}" aria-label="Edit"><i class="fa-solid fa-pen"></i></button>
          <div class="pz-qty"><button type="button" data-line="${i}" data-q="-1">${d.qty > 1 ? "&minus;" : '<i class="fa-solid fa-trash-can" style="margin:0"></i>'}</button><span>${d.qty}</span><button type="button" data-line="${i}" data-q="1">+</button></div>
          <div class="p">${money(c.price)}</div></div>`;
      }).join("");
    }
    // side panel
    root.querySelectorAll("#pz-method button").forEach((b) => b.classList.toggle("on", (b.dataset.method === "delivery") === order.delivery));
    const acct = account();
    const b = acct.buildings.find((x) => x.id === order.building);
    $("pz-where-k").textContent = order.delivery ? "Deliver to" : "Pick up from";
    $("pz-where-v").textContent = order.delivery ? (b ? (b.name ? b.name + " · " : "") + b.label : "Choose an address") : "Your Pagliacci store";
    $("pz-when-v").textContent = order.slotLabel || "ASAP";
    const c = acct.cards.find((x) => x.id === order.card);
    $("pz-pay-v").textContent = c ? `${c.brand} ••${c.last4}` : "No usable card saved";
    const presets = [15, 18, 20];
    $("pz-tips").innerHTML = presets.map((p) => `<button type="button" data-tip="${p}" class="${order.tip === p ? "on" : ""}">${p}%</button>`).join("") +
      `<button type="button" data-tip="other" class="${presets.includes(order.tip) ? "" : "on"}">${presets.includes(order.tip) ? "Other" : order.tip + "%"}</button>`;
    const q = quoteData;
    const rows = [];
    if (q) {
      rows.push(["Subtotal", q.subtotal]);
      if (q.discount) rows.push(["Discount", -q.discount]);
      const fees = q.base - q.subtotal + (q.discount || 0);
      rows.push([q.delivery ? "Delivery + tax" : "Tax", fees]);
      rows.push([`Tip (${q.tip_pct}%)`, q.tip]);
    }
    $("pz-totals").innerHTML = rows.map(([k, v]) => `<div class="pz-tot"><span>${k}</span><span>${money(v)}</span></div>`).join("") +
      (q ? `<div class="pz-tot g"><span>Total</span><span>${money(q.total)}</span></div>` : "");
    $("pz-hold").disabled = !q || holding;
    $("pz-hold-sub").textContent = q ? `Charges ${q.card.brand} ••${q.card.last4} · ${q.slot ? (q.delivery ? "delivered " : "ready ") + q.slot_label : "ASAP"}` : "";
    cartBadge();
  }

  let quoteTimer = null;
  function refreshQuote() {
    quoteData = null;
    const seq = ++quoteSeq;
    $("pz-cart-err").hidden = true;
    renderCart();
    if (!cart.length || !M) return;
    clearTimeout(quoteTimer);
    quoteTimer = setTimeout(async () => {
      try {
        const q = await api(root.dataset.quoteUrl, orderBody());
        if (seq !== quoteSeq) return;
        q.lines.forEach((d, i) => { if (cart[i]) { cart[i].desc = d; cart[i].price = d.price; cart[i].line = d.line; } });
        quoteData = q;
        save();
      } catch (e) {
        if (seq !== quoteSeq) return;
        $("pz-cart-err").textContent = e.message;
        $("pz-cart-err").hidden = false;
      }
      renderCart();
    }, 200);
  }

  function orderBody() {
    return { cart: cart.map((c) => c.line), delivery: order.delivery, building: order.delivery ? order.building : null,
      slot: order.slot, tip: order.tip, card: order.card };
  }

  $("pz-lines").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.edit) {
      const i = Number(b.dataset.edit), line = cart[i].line;
      if (catOf(line.cat) && line.cat === M.pizza_cat) openBuilder(line, { edit: i });
      else openItem(line, i);
      return;
    }
    if (b.dataset.line) {
      const i = Number(b.dataset.line), line = cart[i].line;
      line.qty += Number(b.dataset.q);
      if (line.qty < 1) cart.splice(i, 1);
      line.qty = Math.min(25, line.qty);
      save(); refreshQuote();
    }
  });

  $("pz-method").addEventListener("click", (e) => {
    const b = e.target.closest("[data-method]");
    if (!b) return;
    const delivery = b.dataset.method === "delivery";
    if (delivery === order.delivery) return;
    if (delivery && !account().buildings.some((x) => x.allow)) { toast("There's no saved delivery address on the account."); return; }
    order.delivery = delivery;
    order.slot = null; order.slotLabel = "ASAP";   // pickup and delivery have different times
    save(); howText(); refreshQuote();
  });

  $("pz-where").addEventListener("click", () => {
    if (!order.delivery) return;
    const opts = account().buildings.map((b) => `<button type="button" class="pz-row ${b.id === order.building ? "on" : ""}" data-bld="${b.id}" ${b.allow ? "" : "disabled"}>
      <div><div class="pz-v">${esc(b.name || b.label)}</div><div class="pz-k">${esc(b.label)}${b.city ? ", " + esc(b.city) : ""}${b.allow ? "" : " · Pagliacci doesn't deliver here right now"}</div></div>${b.primary ? "<span>Home</span>" : ""}</button>`).join("");
    sheet(`<div class="pz-h">Deliver to</div><div class="pz-opts">${opts || '<div class="pz-note">No saved addresses. Add one on pagliacci.com.</div>'}</div>
      <div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-close>Close</button></div>`, (b) => {
      if (!b.dataset.bld) return;
      order.building = Number(b.dataset.bld); closeSheet(); save(); howText(); refreshQuote();
    });
  });

  $("pz-pay").addEventListener("click", () => {
    const opts = account().cards.map((c) => {
      const ok = c.usable && (order.delivery ? c.delivery : c.pickup);
      const why = c.needs_cvv ? "Needs its security code every time - can't be used from here" : ok ? (c.primary ? "Primary card" : "") : `Not allowed for ${order.delivery ? "delivery" : "pickup"}`;
      return `<button type="button" class="pz-row ${c.id === order.card ? "on" : ""}" data-card="${c.id}" ${ok ? "" : "disabled"}><div><div class="pz-v">${esc(c.brand)} ••${esc(c.last4)}</div><div class="pz-k">${esc(why)}</div></div></button>`;
    }).join("");
    sheet(`<div class="pz-h">Pay with</div><div class="pz-opts">${opts || '<div class="pz-note">No saved cards. Add one on pagliacci.com.</div>'}</div>
      <div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-close>Close</button></div>`, (b) => {
      if (!b.dataset.card) return;
      order.card = Number(b.dataset.card); closeSheet(); save(); refreshQuote();
    });
  });

  $("pz-tips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-tip]");
    if (!b) return;
    if (b.dataset.tip !== "other") { order.tip = Number(b.dataset.tip); save(); refreshQuote(); return; }
    const opts = [0, 10, 22, 25, 30, 35].map((p) => `<button type="button" class="pz-slot ${order.tip === p ? "on" : ""}" data-pct="${p}">${p}%</button>`).join("");
    sheet(`<div class="pz-h">Tip</div><div class="pz-slots">${opts}</div><div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-close>Close</button></div>`, (x) => {
      if (x.dataset.pct === undefined) return;
      order.tip = Number(x.dataset.pct); closeSheet(); save(); refreshQuote();
    });
  });

  // ---- when -----------------------------------------------------------------
  $("pz-when").addEventListener("click", () => openWhen("today"));
  $("pz-how").addEventListener("click", () => { show("cart"); });
  async function openWhen(day) {
    const head = `<div class="pz-h">${order.delivery ? "Deliver" : "Ready for pickup"} <em>order now for later - pick a time</em></div>
      <div class="pz-seg" style="display:inline-flex"><button type="button" data-day="today" class="${day === "today" ? "on" : ""}">Today</button><button type="button" data-day="tomorrow" class="${day === "tomorrow" ? "on" : ""}">Tomorrow</button></div>`;
    const onClick = (b) => {
      if (b.dataset.day) { openWhen(b.dataset.day); return; }
      if (b.dataset.slot === undefined) return;
      order.slot = b.dataset.slot || null;
      order.slotLabel = b.dataset.slot ? b.dataset.label : "ASAP";
      closeSheet(); howText(); refreshQuote();
    };
    sheet(head + '<div class="pz-note" style="margin-top:12px">Loading times&hellip;</div>', onClick);
    let found;
    try {
      found = await api(`${root.dataset.slotsUrl}?day=${day}${order.delivery ? "" : "&pickup=1"}`);
    } catch (e) {
      sheet(head + `<div class="pz-err" style="margin-top:12px">${esc(e.message)}</div>`, onClick);
      return;
    }
    const wins = found.windows || [];
    const asap = day === "today" ? `<button type="button" class="pz-row ${order.slot ? "" : "on"}" data-slot="" style="margin-top:12px"><div class="pz-v">As soon as possible</div></button>` : "";
    const grid = wins.length ? `<div class="pz-slots">${wins.map((w) => `<button type="button" class="pz-slot ${w.slot === order.slot ? "on" : ""}" data-slot="${esc(w.slot)}" data-label="${esc(w.label)}">${esc(w.label.replace(/ (today|tomorrow)$/, ""))}</button>`).join("")}</div>`
      : `<div class="pz-note" style="margin-top:12px">No times open ${day}.${found.next_available_date ? " Next open day: " + esc(found.next_available_date) + "." : ""}</div>`;
    sheet(head + asap + grid + '<div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-close>Close</button></div>', onClick);
  }

  // ---- hold to place ------------------------------------------------------------
  let holding = false, holdTimer = null;
  const fill = $("pz-hold-fill");
  function holdStart(e) {
    if ($("pz-hold").disabled || holding) return;
    e.preventDefault();
    fill.classList.remove("go"); void fill.offsetWidth; fill.classList.add("go");
    $("pz-hold-text").textContent = "Keep holding…";
    holdTimer = setTimeout(() => { holdTimer = null; holdDone(); }, 1500);
  }
  function holdCancel() {
    if (!holdTimer) return;
    clearTimeout(holdTimer); holdTimer = null;
    fill.classList.remove("go");
    $("pz-hold-text").textContent = "Hold to place order";
  }
  $("pz-hold").addEventListener("pointerdown", holdStart);
  for (const ev of ["pointerup", "pointerleave", "pointercancel"]) $("pz-hold").addEventListener(ev, holdCancel);
  $("pz-hold").addEventListener("contextmenu", (e) => e.preventDefault());

  function holdDone() {
    fill.classList.remove("go");
    $("pz-hold-text").textContent = "Hold to place order";
    if (account().pin_required) askPin(); else place("");
  }

  function askPin() {
    let pin = "";
    const draw = () => sheet(`<div class="pz-h">Enter the ordering PIN</div><div class="pz-pin">${"•".repeat(pin.length) || "&nbsp;"}</div>
      <div class="pz-keys">${[1, 2, 3, 4, 5, 6, 7, 8, 9, "C", 0, "OK"].map((k) => `<button type="button" data-k="${k}">${k}</button>`).join("")}</div>
      <div class="pz-sheet-acts"><button type="button" class="pz-ghost" data-close>Cancel</button></div>`, (b) => {
      const k = b.dataset.k;
      if (k === undefined) return;
      if (k === "C") pin = "";
      else if (k === "OK") { closeSheet(); place(pin); return; }
      else if (pin.length < 12) pin += k;
      draw();
    });
    draw();
  }

  async function place(pin) {
    if (!quoteData) return;
    holding = true;
    $("pz-hold").disabled = true;
    $("pz-hold-text").textContent = "Placing your order…";
    try {
      const r = await api(root.dataset.placeUrl, { ...orderBody(), token: quoteData.token, pin });
      const eta = r.promise_label ? `${quoteData.delivery ? "Arrives" : "Ready"} around ${esc(r.promise_label)}` : "";
      sheet(`<div class="pz-done"><i class="fa-solid fa-circle-check"></i>
        <div class="big">${r.status === "duplicate" ? "Already ordered" : "Order placed"}</div>
        <div>Order #${esc(r.order_id)}${r.nightly_id ? ` · ticket ${esc(r.nightly_id)}` : ""}</div>
        <div class="pz-note" style="margin-top:8px">${eta || esc(r.message)}</div></div>
        <div class="pz-sheet-acts"><button type="button" class="pz-big" data-close>Done</button></div>`);
      cart = []; quoteData = null; order.slot = null; order.slotLabel = "ASAP";
      save(); howText(); show("menu"); cartBadge();
    } catch (e) {
      $("pz-cart-err").textContent = e.message;
      $("pz-cart-err").hidden = false;
      refreshQuote();
      setTimeout(() => { $("pz-cart-err").textContent = e.message; $("pz-cart-err").hidden = false; }, 600);
    } finally {
      holding = false;
      $("pz-hold-text").textContent = "Hold to place order";
      renderCart();
    }
  }

  // ---- top bar ----------------------------------------------------------------
  $("pz-cartbtn").addEventListener("click", () => show("cart"));
  $("pz-cart-back").addEventListener("click", () => show("menu"));
  $("pz-voice").addEventListener("click", () => {
    sheet(`<div class="pz-h"><i class="fa-solid fa-microphone"></i>Order by voice</div>
      <p>Ask the assistant, for example: <b>"Order pizza"</b>, <b>"Same as last time"</b>, or <b>"A large half Brooklyn Bridge, half Margherita with mushrooms, delivered at 6:30"</b>.</p>
      <p class="pz-note">It reads back every pizza, the address, the time and the total, and only orders after you say yes.</p>
      <div class="pz-sheet-acts"><button type="button" class="pz-big" data-close>Got it</button></div>`);
  });

  start();
})();
