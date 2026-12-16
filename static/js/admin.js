(() => {
  "use strict";

  const state = {
    csrfToken: "",
    settings: {
      shop_name: "FreshMart.",
      currency_symbol: "₹",
      auto_print_enabled: true,
      sound_enabled: true,
      admin_pin_enabled: false,
    },
    categories: [],
    orders: [],
    products: [],
    statusFilter: "active",
    activeView: "live",
    stream: null,
    printQueue: [],
    isPrinting: false,
  };

  const STATUS_LABELS = {
    placed: "Placed",
    preparing: "Preparing",
    out_for_delivery: "Out for Delivery",
    delivered: "Delivered",
    cancelled: "Cancelled",
  };

  const PRODUCT_IMAGES = [
    "/static/images/products/apples.svg",
    "/static/images/products/bananas.svg",
    "/static/images/products/avocado.svg",
    "/static/images/products/tomatoes.svg",
    "/static/images/products/spinach.svg",
    "/static/images/products/milk.svg",
    "/static/images/products/yogurt.svg",
    "/static/images/products/eggs.svg",
    "/static/images/products/bread.svg",
    "/static/images/products/olive_oil.svg",
    "/static/images/products/rice.svg",
    "/static/images/products/coffee.svg",
  ];

  function fmtMoney(paise) {
    const sym = state.settings.currency_symbol || "₹";
    return `${sym}${(Number(paise || 0) / 100).toFixed(2)}`;
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "style") node.setAttribute("style", v);
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null) node.setAttribute(k, String(v));
    }
    for (const child of Array.isArray(children) ? children : [children]) {
      if (child === null || child === undefined) continue;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  function showToast(msg) {
    const stack = document.getElementById("toastStack");
    const toast = el("div", { class: "toast", text: msg });
    stack.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.2s ease";
      setTimeout(() => toast.remove(), 220);
    }, 2600);
  }

  async function apiFetch(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.method && options.method !== "GET") {
      headers["Content-Type"] = "application/json";
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    const resp = await fetch(url, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `Error (${resp.status})`);
    return data;
  }

  function playPosChime() {
    if (!state.settings.sound_enabled) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const now = ctx.currentTime;
      [880, 1174.66].forEach((freq, i) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + i * 0.11);
        gain.gain.setValueAtTime(0.08, now + i * 0.11);
        gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.11 + 0.28);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + i * 0.11);
        osc.stop(now + i * 0.11 + 0.3);
      });
    } catch {
      /* AudioContext may wait for user gesture */
    }
  }

  // -----------------------------
  // Thermal Receipt & Auto-Print
  // -----------------------------

  function buildReceiptElement(order) {
    const s = state.settings;
    const root = el("div", {});

    root.appendChild(
      el("div", { class: "receipt-center" }, [
        el("div", { class: "receipt-bold", style: "font-size: 16px;", text: s.shop_name || "FreshMart." }),
        s.shop_address ? el("div", { text: s.shop_address }) : null,
        s.shop_phone ? el("div", { text: `Tel: ${s.shop_phone}` }) : null,
        s.gst_number ? el("div", { text: `GSTIN: ${s.gst_number}` }) : null,
      ])
    );

    root.appendChild(el("div", { class: "receipt-divider" }));
    root.appendChild(
      el("div", { class: "receipt-row receipt-bold" }, [
        el("span", { text: `BILL: ${order.order_code}` }),
        el("span", { text: order.payment_method === "razorpay" ? "PAID (RZP)" : "COD" }),
      ])
    );
    root.appendChild(el("div", { text: `Date: ${new Date(order.created_at).toLocaleString()}` }));
    root.appendChild(el("div", { text: `Customer: ${order.customer_name}` }));
    root.appendChild(el("div", { text: `Phone: ${order.customer_phone}` }));
    root.appendChild(el("div", { text: `Addr: ${order.customer_address}` }));

    if (order.special_note) {
      root.appendChild(el("div", { class: "receipt-bold", style: "margin-top: 4px;", text: `NOTE: ${order.special_note}` }));
    }

    root.appendChild(el("div", { class: "receipt-divider" }));
    root.appendChild(
      el("div", { class: "receipt-row receipt-bold" }, [
        el("span", { text: "ITEM" }),
        el("span", { text: "AMT" }),
      ])
    );

    (order.items || []).forEach((it) => {
      root.appendChild(
        el("div", { class: "receipt-row" }, [
          el("span", { text: `${it.quantity}x ${it.product_name} (${it.unit})` }),
          el("span", { text: fmtMoney(it.line_total_paise) }),
        ])
      );
    });

    root.appendChild(el("div", { class: "receipt-divider" }));
    root.appendChild(
      el("div", { class: "receipt-row" }, [el("span", { text: "Subtotal" }), el("span", { text: fmtMoney(order.subtotal_paise) })])
    );
    if (order.discount_paise > 0) {
      root.appendChild(
        el("div", { class: "receipt-row" }, [
          el("span", { text: "Stamp Reward (10%)" }),
          el("span", { text: `-${fmtMoney(order.discount_paise)}` }),
        ])
      );
    }
    root.appendChild(
      el("div", { class: "receipt-row" }, [
        el("span", { text: "Delivery" }),
        el("span", { text: order.delivery_fee_paise === 0 ? "FREE" : fmtMoney(order.delivery_fee_paise) }),
      ])
    );
    root.appendChild(el("div", { class: "receipt-divider" }));
    root.appendChild(
      el("div", { class: "receipt-row receipt-bold", style: "font-size: 14px;" }, [
        el("span", { text: "TOTAL" }),
        el("span", { text: fmtMoney(order.total_paise) }),
      ])
    );
    root.appendChild(el("div", { class: "receipt-divider" }));
    root.appendChild(
      el("div", { class: "receipt-center", style: "margin-top: 6px;" }, [
        el("div", { text: "Thank you for shopping fresh!" }),
        el("div", { text: "Collect 5 stamps for 10% OFF" }),
      ])
    );
    return root;
  }

  function enqueuePrint(order, forceBrowser = false) {
    state.printQueue.push({ order, forceBrowser });
    processPrintQueue();
  }

  async function processPrintQueue() {
    if (state.isPrinting || state.printQueue.length === 0) return;
    state.isPrinting = true;
    const { order, forceBrowser } = state.printQueue.shift();

    const useNative =
      !forceBrowser &&
      order.id &&
      state.printerConfig &&
      state.printerConfig.print_mode === "native_silent";

    if (useNative) {
      try {
        const res = await apiFetch(`/api/admin/orders/${order.id}/print-native`, {
          method: "POST",
          body: "{}",
        });
        upsertOrder(res.order);
        renderPrintLog();
        renderOrders();
        showToast(`Printed ${order.order_code} to ${res.printer || "Windows Printer"}`);
        state.isPrinting = false;
        if (state.printQueue.length > 0) setTimeout(processPrintQueue, 200);
        return;
      } catch (err) {
        showToast(`${err.message} — opening browser print fallback`);
      }
    }

    const printRoot = document.getElementById("printReceiptRoot");
    printRoot.innerHTML = "";
    printRoot.appendChild(buildReceiptElement(order));

    if (order.id) {
      try {
        const res = await apiFetch(`/api/admin/orders/${order.id}/mark-printed`, { method: "POST", body: "{}" });
        upsertOrder(res.order);
        renderPrintLog();
        renderOrders();
      } catch {
        /* non-fatal */
      }
    }

    await new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        window.removeEventListener("afterprint", finish);
        resolve();
      };
      window.addEventListener("afterprint", finish);
      setTimeout(() => {
        window.print();
        setTimeout(finish, 900);
      }, 120);
    });

    state.isPrinting = false;
    if (state.printQueue.length > 0) {
      setTimeout(processPrintQueue, 250);
    }
  }

  function openReceiptModal(order) {
    const preview = buildReceiptElement(order);
    preview.style.fontFamily = "'Courier New', Courier, monospace";
    preview.style.fontSize = "12px";
    preview.style.lineHeight = "1.45";
    preview.style.background = "#faf9f5";
    preview.style.padding = "18px";
    preview.style.borderRadius = "16px";
    preview.style.border = "1px dashed var(--border-strong)";

    openModal(
      el("div", { style: "display: flex; flex-direction: column; gap: 14px;" }, [
        el("div", { style: "display: flex; justify-content: space-between; align-items: center;" }, [
          el("h3", { class: "card-title", text: `Bill Preview • ${order.order_code}` }),
          el("button", { class: "icon-square-btn", text: "×", onclick: closeAdminModal }),
        ]),
        preview,
        el("button", {
          class: "btn-dark",
          style: "width: 100%;",
          text: "Print Bill Now",
          onclick: () => {
            closeAdminModal();
            enqueuePrint(order);
          },
        }),
      ])
    );
  }

  // -----------------------------
  // Modals
  // -----------------------------

  function closeAdminModal() {
    document.getElementById("adminBackdrop").classList.remove("open");
    document.getElementById("adminModal").classList.remove("open");
  }

  function openModal(contentNode) {
    const card = document.getElementById("adminModalCard");
    card.innerHTML = "";
    card.appendChild(contentNode);
    document.getElementById("adminBackdrop").classList.add("open");
    document.getElementById("adminModal").classList.add("open");
  }

  function openProductModal(existing = null) {
    const nameIn = el("input", { class: "input", type: "text", value: existing ? existing.name : "", placeholder: "Organic Honeycrisp Apples" });
    const catSel = el(
      "select",
      { class: "input" },
      state.categories.map((c) => {
        const opt = el("option", { value: c, text: c });
        if (existing && existing.category === c) opt.selected = true;
        return opt;
      })
    );
    const priceIn = el("input", {
      class: "input",
      type: "number",
      step: "0.5",
      min: "0",
      value: existing ? (existing.price_paise / 100).toFixed(2) : "99",
    });
    const unitIn = el("input", { class: "input", type: "text", value: existing ? existing.unit : "1 kg", placeholder: "1 kg / 500 g" });
    const stockIn = el("input", { class: "input", type: "number", min: "0", value: existing ? String(existing.stock) : "25" });
    const badgeIn = el("input", { class: "input", type: "text", value: existing ? existing.badge : "", placeholder: "Fresh / Organic" });
    const descIn = el("input", { class: "input", type: "text", value: existing ? existing.description : "", placeholder: "Short description" });
    const imgSel = el(
      "select",
      { class: "input" },
      PRODUCT_IMAGES.map((url) => {
        const label = url.split("/").pop().replace(".svg", "");
        const opt = el("option", { value: url, text: label });
        if (existing && existing.image_url === url) opt.selected = true;
        return opt;
      })
    );

    const saveBtn = el("button", {
      class: "btn-dark",
      style: "width: 100%; padding: 12px;",
      text: existing ? "Update Product" : "Create Product",
      onclick: async () => {
        saveBtn.disabled = true;
        try {
          const payload = {
            name: nameIn.value.trim(),
            category: catSel.value,
            price_rupees: parseFloat(priceIn.value || "0"),
            unit: unitIn.value.trim(),
            stock: parseInt(stockIn.value || "0", 10),
            badge: badgeIn.value.trim(),
            description: descIn.value.trim(),
            image_url: imgSel.value,
          };
          if (existing) {
            const res = await apiFetch(`/api/admin/products/${existing.id}`, {
              method: "PATCH",
              body: JSON.stringify(payload),
            });
            upsertProduct(res.product);
            showToast(`Updated ${res.product.name}`);
          } else {
            const res = await apiFetch("/api/admin/products", {
              method: "POST",
              body: JSON.stringify(payload),
            });
            state.products.unshift(res.product);
            showToast(`Added ${res.product.name}`);
          }
          closeAdminModal();
          renderProducts();
        } catch (err) {
          showToast(err.message);
        } finally {
          saveBtn.disabled = false;
        }
      },
    });

    openModal(
      el("div", { style: "display: flex; flex-direction: column; gap: 12px;" }, [
        el("div", { style: "display: flex; justify-content: space-between; align-items: center;" }, [
          el("h3", { class: "card-title", text: existing ? "Edit Product" : "Add Product" }),
          el("button", { class: "icon-square-btn", text: "×", onclick: closeAdminModal }),
        ]),
        el("div", { class: "field" }, [el("label", { text: "Product Name" }), nameIn]),
        el("div", { class: "grid-2" }, [
          el("div", { class: "field" }, [el("label", { text: "Category" }), catSel]),
          el("div", { class: "field" }, [el("label", { text: "Illustration" }), imgSel]),
        ]),
        el("div", { class: "grid-3" }, [
          el("div", { class: "field" }, [el("label", { text: "Price (₹)" }), priceIn]),
          el("div", { class: "field" }, [el("label", { text: "Unit" }), unitIn]),
          el("div", { class: "field" }, [el("label", { text: "Stock" }), stockIn]),
        ]),
        el("div", { class: "field" }, [el("label", { text: "Badge" }), badgeIn]),
        el("div", { class: "field" }, [el("label", { text: "Description" }), descIn]),
        saveBtn,
      ])
    );
  }

  function showPinUnlockModal() {
    const pinIn = el("input", { class: "input", type: "password", placeholder: "Enter Counter PIN" });
    const btn = el("button", {
      class: "btn-dark",
      style: "width: 100%;",
      text: "Unlock Counter",
      onclick: async () => {
        try {
          await apiFetch("/api/admin/unlock", { method: "POST", body: JSON.stringify({ pin: pinIn.value }) });
          closeAdminModal();
          await loadAdminBootstrap();
        } catch (err) {
          showToast(err.message);
        }
      },
    });
    openModal(
      el("div", { style: "display: flex; flex-direction: column; gap: 14px;" }, [
        el("h3", { class: "card-title", text: "Counter PIN Required" }),
        el("div", { class: "field" }, [el("label", { text: "Shopkeeper PIN" }), pinIn]),
        btn,
      ])
    );
  }

  // -----------------------------
  // Renderers
  // -----------------------------

  function renderAnalytics() {
    const valid = state.orders.filter((o) => o.order_status !== "cancelled");
    const revenue = valid.reduce((acc, o) => acc + Number(o.total_paise || 0), 0);
    const rzpCount = valid.filter((o) => o.payment_method === "razorpay").length;
    const codCount = valid.filter((o) => o.payment_method === "cod").length;
    const stampCount = valid.filter((o) => o.discount_applied).length;
    const outNow = valid.filter((o) => o.order_status === "out_for_delivery").length;
    const doneOrOut = valid.filter((o) => o.order_status === "out_for_delivery" || o.order_status === "delivered").length;
    const pct = valid.length ? Math.round((doneOrOut / valid.length) * 100) : 0;
    const pendingCount = valid.filter((o) => o.order_status !== "delivered").length;

    document.getElementById("statRevenue").textContent = fmtMoney(revenue);
    document.getElementById("statRevenueSub").textContent = `${valid.length} confirmed order${valid.length === 1 ? "" : "s"}`;
    document.getElementById("mixRzp").textContent = String(rzpCount);
    document.getElementById("mixCod").textContent = String(codCount);
    document.getElementById("mixStamps").textContent = String(stampCount);
    document.getElementById("mixTotalCenter").textContent = String(valid.length);

    const totalOrders = Math.max(1, valid.length);
    document.getElementById("mixRingRzp").style.strokeDashoffset = String(276.46 * (1 - rzpCount / totalOrders));
    document.getElementById("mixRingCod").style.strokeDashoffset = String(194.78 * (1 - codCount / totalOrders));

    document.getElementById("statFulfillmentPct").textContent = `${pct}%`;
    document.getElementById("statOutCount").textContent = `${outNow} Out Now`;
    document.getElementById("adminFulfillPointer").style.left = `${pct}%`;

    const badge = document.getElementById("pendingOrdersBadge");
    badge.textContent = String(pendingCount);
  }

  function renderOrders() {
    const grid = document.getElementById("adminOrdersGrid");
    grid.innerHTML = "";

    const filtered = state.orders.filter((o) => {
      if (state.statusFilter === "active") return o.order_status !== "delivered" && o.order_status !== "cancelled";
      if (state.statusFilter === "out_for_delivery") return o.order_status === "out_for_delivery";
      if (state.statusFilter === "delivered") return o.order_status === "delivered";
      return true;
    });

    if (filtered.length === 0) {
      grid.appendChild(
        el("div", {
          class: "bento-card",
          style: "text-align: center; padding: 38px; color: var(--ink-secondary);",
          text: "No orders in this queue yet. Incoming customer orders appear here live and auto-print.",
        })
      );
      return;
    }

    filtered.forEach((o) => {
      const statusSteps = ["placed", "preparing", "out_for_delivery", "delivered", "cancelled"];
      const controls = el(
        "div",
        { style: "display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px;" },
        statusSteps.map((st) =>
          el("button", {
            class: `chip ${o.order_status === st ? "active" : ""}`,
            style: "padding: 7px 12px; font-size: 12px;",
            text: STATUS_LABELS[st],
            onclick: async () => {
              try {
                const res = await apiFetch(`/api/admin/orders/${o.id}/status`, {
                  method: "PATCH",
                  body: JSON.stringify({ order_status: st }),
                });
                upsertOrder(res.order);
                renderAnalytics();
                renderOrders();
                showToast(`${o.order_code} marked ${STATUS_LABELS[st]}`);
              } catch (err) {
                showToast(err.message);
              }
            },
          })
        )
      );

      const itemsWrap = el(
        "div",
        { style: "display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px;" },
        (o.items || []).map((it) =>
          el("span", {
            style: "padding: 5px 11px; border-radius: 999px; background: var(--surface-stone); font-size: 12px; font-weight: 500;",
            text: `${it.quantity}× ${it.product_name} (${fmtMoney(it.line_total_paise)})`,
          })
        )
      );

      const card = el("article", { class: "bento-card" }, [
        el("div", { style: "display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap;" }, [
          el("div", {}, [
            el("div", { style: "display: flex; align-items: center; gap: 8px; flex-wrap: wrap;" }, [
              el("strong", { style: "font-size: 19px;", text: o.order_code }),
              el("span", { class: `status-badge status-${o.order_status}`, text: STATUS_LABELS[o.order_status] }),
              el("span", {
                class: "status-badge",
                style: o.payment_status === "paid" ? "background: #e2f3d8; color: #1f642c;" : "background: var(--surface-cream); color: #5c4200;",
                text: o.payment_method === "razorpay" ? `Razorpay (${o.payment_status})` : `COD (${o.payment_status})`,
              }),
              o.printed_at
                ? el("span", { class: "status-badge", style: "background: #eae8e1;", text: "✓ Printed" })
                : null,
            ]),
            el("div", {
              style: "margin-top: 5px; font-size: 13px; font-weight: 600;",
              text: `${o.customer_name} • ${o.customer_phone}`,
            }),
            el("div", {
              style: "font-size: 12px; color: var(--ink-secondary);",
              text: `${o.customer_address} • ${new Date(o.created_at).toLocaleString()}`,
            }),
          ]),
          el("div", { style: "display: flex; align-items: center; gap: 10px;" }, [
            el("div", { style: "text-align: right;" }, [
              el("div", { class: "price-tag tabular", text: fmtMoney(o.total_paise) }),
              o.discount_applied
                ? el("div", { style: "font-size: 11px; color: var(--accent-success);", text: "10% Stamp Reward" })
                : null,
            ]),
            el("button", { class: "btn-soft", text: "Bill / Print", onclick: () => openReceiptModal(o) }),
          ]),
        ]),
        itemsWrap,
        o.special_note
          ? el("div", {
              style: "margin-top: 10px; padding: 9px 12px; border-radius: 12px; background: var(--surface-cream); font-size: 12px; font-weight: 600;",
              text: `Customer Special Note: ${o.special_note}`,
            })
          : null,
        controls,
      ]);

      grid.appendChild(card);
    });
  }

  function renderProducts() {
    const grid = document.getElementById("adminProductsGrid");
    grid.innerHTML = "";
    state.products.forEach((p) => {
      const card = el("div", { class: "product-card", style: p.is_active ? "" : "opacity: 0.6;" }, [
        el("div", {}, [
          el("div", { class: "product-media" }, [
            el("img", { src: p.image_url, alt: p.name }),
            el("span", { class: "product-badge", text: p.category }),
            el("span", { class: `stock-pill ${p.stock <= 5 ? "low" : ""}`, text: `Stock: ${p.stock}` }),
          ]),
          el("div", { style: "margin-top: 10px;" }, [
            el("h3", { class: "product-title", text: p.name }),
            el("div", { class: "tabular", style: "font-size: 13px; color: var(--ink-secondary); margin-top: 3px;", text: `${fmtMoney(p.price_paise)} / ${p.unit}` }),
          ]),
        ]),
        el("div", { style: "display: flex; flex-wrap: wrap; gap: 6px;" }, [
          el("button", {
            class: "btn-soft",
            text: "+5 Stock",
            onclick: () => adjustStock(p, 5),
          }),
          el("button", {
            class: "btn-soft",
            text: "-1",
            onclick: () => adjustStock(p, -1),
          }),
          el("button", {
            class: "btn-soft",
            text: "Edit",
            onclick: () => openProductModal(p),
          }),
          el("button", {
            class: "btn-soft",
            text: p.is_active ? "Hide" : "Show",
            onclick: () => toggleProductActive(p),
          }),
        ]),
      ]);
      grid.appendChild(card);
    });
  }

  async function adjustStock(product, delta) {
    const nextStock = Math.max(0, product.stock + delta);
    try {
      const res = await apiFetch(`/api/admin/products/${product.id}`, {
        method: "PATCH",
        body: JSON.stringify({ stock: nextStock }),
      });
      upsertProduct(res.product);
      renderProducts();
    } catch (err) {
      showToast(err.message);
    }
  }

  async function toggleProductActive(product) {
    try {
      const res = await apiFetch(`/api/admin/products/${product.id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_active: !product.is_active }),
      });
      upsertProduct(res.product);
      renderProducts();
      showToast(`${res.product.name} ${res.product.is_active ? "visible" : "hidden"}`);
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderPrintLog() {
    const wrap = document.getElementById("printLogList");
    wrap.innerHTML = "";
    state.orders.slice(0, 25).forEach((o) => {
      wrap.appendChild(
        el("div", { class: "bento-card", style: "padding: 14px 18px; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;" }, [
          el("div", {}, [
            el("strong", { text: `${o.order_code} • ${o.customer_name}` }),
            el("div", {
              style: "font-size: 12px; color: var(--ink-secondary);",
              text: o.printed_at
                ? `Printed at ${new Date(o.printed_at).toLocaleString()}`
                : "Not printed yet",
            }),
          ]),
          el("div", { style: "display: flex; align-items: center; gap: 10px;" }, [
            el("span", { class: "price-tag tabular", text: fmtMoney(o.total_paise) }),
            el("button", { class: "btn-dark", style: "padding: 8px 14px; font-size: 12px;", text: "Print Bill", onclick: () => enqueuePrint(o) }),
          ]),
        ])
      );
    });
  }

  function renderSettingsForm() {
    const s = state.settings;
    const isOpen = s.store_is_open !== false;
    document.getElementById("adminBrandName").textContent = s.shop_name || "FreshMart.";
    document.getElementById("storeOpenSwitch").classList.toggle("on", isOpen);
    document.getElementById("storeOpenLabel").textContent = isOpen ? "Shop Open" : "Shop Closed";
    const pill = document.getElementById("storeOpenPill");
    if (pill) {
      pill.style.background = isOpen ? "#e3f2d6" : "#fbe3df";
      pill.style.color = isOpen ? "#1f5e28" : "#9e2a1b";
    }
    document.getElementById("autoPrintSwitch").classList.toggle("on", Boolean(s.auto_print_enabled));
    document.getElementById("soundSwitch").classList.toggle("on", Boolean(s.sound_enabled));

    document.getElementById("setShopName").value = s.shop_name || "";
    document.getElementById("setShopPhone").value = s.shop_phone || "";
    document.getElementById("setShopTagline").value = s.shop_tagline || "";
    document.getElementById("setShopAddress").value = s.shop_address || "";
    document.getElementById("setGst").value = s.gst_number || "";
    document.getElementById("setDeliveryFee").value = String(Math.round((s.delivery_fee_paise || 0) / 100));
    document.getElementById("setFreeThreshold").value = String(Math.round((s.free_delivery_threshold_paise || 0) / 100));
    document.getElementById("setClosedMessage").value = s.store_closed_message || "";
    document.getElementById("setRzpId").value = s.razorpay_key_id_raw || "";
    document.getElementById("setRzpSecret").value = s.has_razorpay_keys ? "••••" : "";

    const pinOn = Boolean(s.admin_pin_enabled);
    document.getElementById("pinEnabledSwitch").classList.toggle("on", pinOn);
    document.getElementById("pinInputWrap").style.display = pinOn ? "flex" : "none";
  }

  function upsertOrder(order) {
    const idx = state.orders.findIndex((o) => o.id === order.id);
    if (idx >= 0) state.orders[idx] = order;
    else state.orders.unshift(order);
  }

  function upsertProduct(product) {
    const idx = state.products.findIndex((p) => p.id === product.id);
    if (idx >= 0) state.products[idx] = product;
    else state.products.unshift(product);
  }

  // -----------------------------
  // Real-Time SSE / Serverless Polling
  // -----------------------------

  let adminPollTimer = null;

  function handleIncomingOrdersBatch(incomingOrders) {
    const existingIds = new Set(state.orders.map((o) => o.id));
    const newlyArrived = incomingOrders.filter((o) => !existingIds.has(o.id));
    state.orders = incomingOrders;
    renderAnalytics();
    renderOrders();
    renderPrintLog();

    newlyArrived.forEach((order) => {
      playPosChime();
      showToast(`New Order ${order.order_code} (${fmtMoney(order.total_paise)})`);
      if (state.settings.auto_print_enabled && !order.printed_at) {
        enqueuePrint(order);
      }
    });
  }

  function startAdminPolling() {
    if (adminPollTimer) return;
    document.getElementById("streamStatusText").textContent = "Live Cloud Sync Active (3s) • Auto-Print Ready";
    adminPollTimer = setInterval(async () => {
      if (document.visibilityState !== "visible") return;
      try {
        const data = await apiFetch("/api/admin/bootstrap");
        if (data.pin_required) return;
        state.products = data.products || state.products;
        renderProducts();
        handleIncomingOrdersBatch(data.orders || []);
      } catch {
        /* retry next tick */
      }
    }, 3000);
  }

  function connectAdminStream() {
    if (state.realtimeMode === "poll") {
      startAdminPolling();
      return;
    }
    if (state.stream) state.stream.close();
    const es = new EventSource("/api/admin/stream");

    es.addEventListener("connected", () => {
      document.getElementById("streamStatusText").textContent = "Live Counter Stream Connected • Auto-Print Ready";
    });

    es.addEventListener("new_order", (ev) => {
      const data = JSON.parse(ev.data);
      const order = data.order;
      if (!order) return;
      const isNew = !state.orders.some((o) => o.id === order.id);
      upsertOrder(order);
      renderAnalytics();
      renderOrders();
      renderPrintLog();

      if (isNew) {
        playPosChime();
        showToast(`New Order ${order.order_code} (${fmtMoney(order.total_paise)})`);
        if (state.settings.auto_print_enabled && !order.printed_at) {
          enqueuePrint(order);
        }
      }
    });

    es.addEventListener("order_updated", (ev) => {
      const data = JSON.parse(ev.data);
      if (data.order) {
        upsertOrder(data.order);
        renderAnalytics();
        renderOrders();
        renderPrintLog();
      }
    });

    es.addEventListener("product_updated", (ev) => {
      const data = JSON.parse(ev.data);
      if (data.product) {
        upsertProduct(data.product);
        renderProducts();
      }
    });

    es.onerror = () => {
      startAdminPolling();
    };

    state.stream = es;
  }

  async function loadPrinters() {
    try {
      const info = await apiFetch("/api/admin/printers");
      const sel = document.getElementById("printerSelect");
      const modeSel = document.getElementById("printModeSelect");
      const hint = document.getElementById("printerStatusHint");
      sel.innerHTML = "";
      sel.appendChild(el("option", { value: "", text: `System Default (${info.default || "Auto"})` }));
      (info.printers || []).forEach((name) => {
        sel.appendChild(el("option", { value: name, text: name }));
      });
      sel.value = info.selected_printer || "";
      modeSel.value = info.print_mode || "native_silent";
      state.printerConfig = {
        printer_name: sel.value,
        print_mode: modeSel.value,
      };
      hint.textContent =
        info.printers && info.printers.length
          ? `${info.printers.length} Windows printer(s) detected • Default: ${info.default || "None"}`
          : "No physical printer detected; Browser Print fallback ready.";
    } catch {
      /* ignore if endpoint unavailable */
    }
  }

  function openDatabaseConfigModal(errMessage = "") {
    const urlInput = el("input", {
      class: "input",
      type: "text",
      placeholder: "postgresql://postgres.REF:PASSWORD@aws-0-REGION.pooler.supabase.com:6543/postgres",
    });
    const saveBtn = el("button", {
      class: "btn-dark",
      style: "width: 100%; padding: 12px;",
      text: "Connect & Sync Orders",
      onclick: async () => {
        saveBtn.disabled = true;
        saveBtn.textContent = "Connecting to Supabase...";
        try {
          await apiFetch("/api/admin/connection", {
            method: "POST",
            body: JSON.stringify({ database_url: urlInput.value.trim() }),
          });
          closeAdminModal();
          showToast("Connected to Supabase database!");
          await loadAdminBootstrap();
        } catch (err) {
          showToast(err.message);
        } finally {
          saveBtn.disabled = false;
          saveBtn.textContent = "Connect & Sync Orders";
        }
      },
    });
    openModal(
      el("div", { style: "display: flex; flex-direction: column; gap: 12px;" }, [
        el("div", { style: "display: flex; justify-content: space-between; align-items: center;" }, [
          el("h3", { class: "card-title", text: "Supabase Database Connection" }),
          el("button", { class: "icon-square-btn", text: "×", onclick: closeAdminModal }),
        ]),
        errMessage
          ? el("div", {
              class: "bento-card bento-cream",
              style: "padding: 10px 12px; font-size: 12px; color: #7a271a;",
              text: errMessage,
            })
          : null,
        el("div", { class: "field" }, [
          el("label", { text: "Supabase Transaction Pooler URI (Port 6543)" }),
          urlInput,
        ]),
        saveBtn,
      ])
    );
  }

  async function loadAdminBootstrap() {
    const data = await apiFetch("/api/admin/bootstrap");
    state.csrfToken = data.csrf_token;
    state.realtimeMode = data.realtime_mode || "sse";
    state.printerConfig = data.printer_config || state.printerConfig || { print_mode: "native_silent" };
    if (data.pin_required) {
      showPinUnlockModal();
      return;
    }
    state.settings = data.settings;
    state.categories = data.categories || [];
    state.orders = data.orders || [];
    state.products = data.products || [];

    renderSettingsForm();
    renderAnalytics();
    renderOrders();
    renderProducts();
    renderPrintLog();
    loadPrinters();
    connectAdminStream();
  }

  function switchView(viewName) {
    state.activeView = viewName;
    document.querySelectorAll(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${viewName}`));
    document.querySelectorAll("[data-view]").forEach((b) => b.classList.toggle("active", b.getAttribute("data-view") === viewName));
  }

  async function init() {
    document.querySelectorAll("[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
    });

    document.querySelectorAll("[data-status-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.statusFilter = btn.getAttribute("data-status-filter");
        document.querySelectorAll("[data-status-filter]").forEach((b) => b.classList.toggle("active", b === btn));
        renderOrders();
      });
    });

    document.getElementById("adminBackdrop").addEventListener("click", closeAdminModal);
    document.getElementById("addProductModalBtn").addEventListener("click", () => openProductModal(null));
    document.getElementById("refreshAdminBtn").addEventListener("click", loadAdminBootstrap);

    document.getElementById("storeOpenSwitch").addEventListener("click", async () => {
      const currentlyOpen = state.settings.store_is_open !== false;
      const next = !currentlyOpen;
      try {
        const res = await apiFetch("/api/admin/settings", {
          method: "PATCH",
          body: JSON.stringify({ store_is_open: next }),
        });
        state.settings = res.settings;
        renderSettingsForm();
        showToast(next ? "Shop is NOW OPEN — accepting customer orders" : "Shop is NOW CLOSED — customer orders paused");
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById("autoPrintSwitch").addEventListener("click", async () => {
      const next = !state.settings.auto_print_enabled;
      const res = await apiFetch("/api/admin/settings", {
        method: "PATCH",
        body: JSON.stringify({ auto_print_enabled: next }),
      });
      state.settings = res.settings;
      renderSettingsForm();
      showToast(`Auto-Print ${next ? "Enabled" : "Paused"}`);
    });

    document.getElementById("soundSwitch").addEventListener("click", async () => {
      const next = !state.settings.sound_enabled;
      const res = await apiFetch("/api/admin/settings", {
        method: "PATCH",
        body: JSON.stringify({ sound_enabled: next }),
      });
      state.settings = res.settings;
      renderSettingsForm();
      if (next) playPosChime();
    });

    document.getElementById("pinEnabledSwitch").addEventListener("click", () => {
      const sw = document.getElementById("pinEnabledSwitch");
      const next = !sw.classList.contains("on");
      sw.classList.toggle("on", next);
      document.getElementById("pinInputWrap").style.display = next ? "flex" : "none";
    });

    document.getElementById("testPrintBtn").addEventListener("click", () => {
      enqueuePrint(
        {
          order_code: "FM-SAMPLE",
          created_at: new Date().toISOString(),
          customer_name: "Sample Customer",
          customer_phone: "9876543210",
          customer_address: "42 Maple Avenue",
          special_note: "Please pack apples separately",
          payment_method: "razorpay",
          subtotal_paise: 30000,
          discount_paise: 3000,
          delivery_fee_paise: 0,
          total_paise: 27000,
          items: [
            { product_name: "Honeycrisp Apples", unit: "1 kg", quantity: 1, line_total_paise: 18000 },
            { product_name: "Free-Range Brown Eggs", unit: "6 pcs", quantity: 1, line_total_paise: 12000 },
          ],
        },
        true
      );
    });

    document.getElementById("refreshPrintersBtn").addEventListener("click", loadPrinters);
    document.getElementById("savePrinterBtn").addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/admin/printer/config", {
          method: "POST",
          body: JSON.stringify({
            printer_name: document.getElementById("printerSelect").value,
            print_mode: document.getElementById("printModeSelect").value,
          }),
        });
        state.printerConfig = res;
        showToast("Printer settings saved!");
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById("testNativePrintBtn").addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/admin/printer/test", { method: "POST", body: "{}" });
        showToast(`Sent test bill to ${res.printer || "Windows Printer"}`);
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById("openDbConfigBtn").addEventListener("click", () => openDatabaseConfigModal());

    document.getElementById("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const pinOn = document.getElementById("pinEnabledSwitch").classList.contains("on");
        const res = await apiFetch("/api/admin/settings", {
          method: "PATCH",
          body: JSON.stringify({
            shop_name: document.getElementById("setShopName").value,
            shop_phone: document.getElementById("setShopPhone").value,
            shop_tagline: document.getElementById("setShopTagline").value,
            shop_address: document.getElementById("setShopAddress").value,
            gst_number: document.getElementById("setGst").value,
            delivery_fee_rupees: parseFloat(document.getElementById("setDeliveryFee").value || "0"),
            free_delivery_threshold_rupees: parseFloat(document.getElementById("setFreeThreshold").value || "0"),
            store_closed_message: document.getElementById("setClosedMessage").value,
            razorpay_key_id: document.getElementById("setRzpId").value,
            razorpay_key_secret: document.getElementById("setRzpSecret").value,
            admin_pin_enabled: pinOn,
            admin_pin: document.getElementById("setAdminPin").value,
          }),
        });
        state.settings = res.settings;
        renderSettingsForm();
        showToast("Settings saved!");
      } catch (err) {
        showToast(err.message);
      }
    });

    try {
      await loadAdminBootstrap();
    } catch (err) {
      showToast(err.message);
      openDatabaseConfigModal(err.message);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
