(() => {
  "use strict";

  let currencySymbol = "₹";

  function fmtMoney(paise) {
    return `${currencySymbol}${(Number(paise || 0) / 100).toFixed(2)}`;
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "style") node.setAttribute("style", v);
      else if (k === "text") node.textContent = v;
      else if (v !== undefined && v !== null) node.setAttribute(k, String(v));
    }
    for (const child of Array.isArray(children) ? children : [children]) {
      if (child === null || child === undefined) continue;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  function renderSnapshot(snap) {
    if (snap.shop) {
      currencySymbol = snap.shop.currency_symbol || "₹";
      document.getElementById("displayShopName").textContent = snap.shop.shop_name || "FreshMart.";
    }

    const ticker = document.getElementById("liveOrderTicker");
    ticker.innerHTML = "";
    const orders = snap.live_orders || [];
    if (snap.shop && snap.shop.store_is_open === false) {
      ticker.appendChild(
        el("span", {
          style: "padding: 9px 14px; border-radius: 999px; background: rgba(217,74,56,0.28); color: #ffb4a2; font-size: 13px; font-weight: 700;",
          text: "SHOP CLOSED — ORDERS PAUSED",
        })
      );
    }
    if (orders.length === 0) {
      ticker.appendChild(
        el("span", { style: "color: var(--ink-on-dark-muted); font-size: 13px;", text: "Counter ready for new orders!" })
      );
    } else {
      const labels = {
        placed: "Placed",
        preparing: "Packing",
        out_for_delivery: "Out for Delivery",
      };
      orders.forEach((o) => {
        const isOut = o.order_status === "out_for_delivery";
        ticker.appendChild(
          el(
            "div",
            {
              style: `padding: 9px 14px; border-radius: 999px; background: ${
                isOut ? "var(--accent-lime)" : "rgba(255,255,255,0.1)"
              }; color: ${isOut ? "#141414" : "#ffffff"}; font-size: 13px; font-weight: 700; display: inline-flex; align-items: center; gap: 8px;`,
            },
            [
              el("span", { text: o.order_code }),
              el("span", { style: "opacity: 0.75; font-weight: 600;", text: labels[o.order_status] || o.order_status }),
            ]
          )
        );
      });
    }

    const grid = document.getElementById("displayProductsGrid");
    grid.innerHTML = "";
    const products = snap.products || [];
    document.getElementById("displayProductCount").textContent = `${products.length} items live`;

    products.forEach((p) => {
      const out = p.stock <= 0;
      grid.appendChild(
        el("div", { class: "product-card", style: out ? "opacity: 0.55;" : "" }, [
          el("div", {}, [
            el("div", { class: "product-media" }, [
              el("img", { src: p.image_url, alt: p.name }),
              p.badge ? el("span", { class: "product-badge", text: p.badge }) : null,
              el("span", {
                class: `stock-pill ${p.stock <= 5 ? "low" : ""}`,
                text: out ? "Sold Out" : `${p.stock} in stock`,
              }),
            ]),
            el("div", { style: "margin-top: 10px;" }, [
              el("div", { class: "card-label", style: "font-size: 10px;", text: p.category }),
              el("h3", { class: "product-title", text: p.name }),
            ]),
          ]),
          el("div", { class: "product-footer" }, [
            el("span", { class: "price-tag tabular", text: fmtMoney(p.price_paise) }),
            el("span", { class: "unit-tag", text: p.unit }),
          ]),
        ])
      );
    });
  }

  function updateClock() {
    document.getElementById("displayClock").textContent = new Date().toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  async function refreshDisplay() {
    const resp = await fetch("/api/display/data");
    const snap = await resp.json();
    renderSnapshot(snap);
    return snap;
  }

  async function init() {
    updateClock();
    setInterval(updateClock, 15000);

    const snap = await refreshDisplay();

    if (snap.realtime_mode === "poll") {
      setInterval(() => {
        if (document.visibilityState === "visible") {
          refreshDisplay().catch(() => {});
        }
      }, 3000);
      return;
    }

    const es = new EventSource("/api/display/stream");
    es.addEventListener("snapshot", (ev) => {
      renderSnapshot(JSON.parse(ev.data));
    });
    es.onerror = () => {
      setInterval(() => {
        if (document.visibilityState === "visible") {
          refreshDisplay().catch(() => {});
        }
      }, 4000);
    };
  }

  document.addEventListener("DOMContentLoaded", init);
})();
