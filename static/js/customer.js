(() => {
  "use strict";

  const state = {
    csrfToken: "",
    settings: {
      shop_name: "FreshMart.",
      currency_symbol: "₹",
      delivery_fee_paise: 2500,
      free_delivery_threshold_paise: 49900,
      razorpay_mode: "demo",
      razorpay_key_id: "",
    },
    categories: [],
    products: [],
    customer: null,
    orders: [],
    cart: loadCartDraft(),
    selectedCategory: "All",
    searchQuery: "",
    paymentMethod: "razorpay",
    applyReward: true,
    activeView: "store",
    customerStream: null,
    storeStream: null,
    lastKnownStamps: 0,
  };

  const STATUS_LABELS = {
    placed: "Order Placed",
    preparing: "Packing at Store",
    out_for_delivery: "Out for Delivery",
    delivered: "Delivered",
    cancelled: "Cancelled",
  };

  function loadCartDraft() {
    try {
      const raw = localStorage.getItem("freshmart_cart_v1");
      return raw ? JSON.parse(raw) : {};
    } catch {
      return {};
    }
  }

  function saveCartDraft() {
    try {
      localStorage.setItem("freshmart_cart_v1", JSON.stringify(state.cart));
    } catch {
      /* ignore storage errors */
    }
  }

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

  function showToast(message) {
    const stack = document.getElementById("toastStack");
    const toast = el("div", { class: "toast", text: message });
    stack.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transform = "translate3d(0, 8px, 0)";
      toast.style.transition = "opacity 0.22s ease, transform 0.22s ease";
      setTimeout(() => toast.remove(), 240);
    }, 2800);
  }

  async function apiFetch(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.method && options.method !== "GET") {
      headers["Content-Type"] = "application/json";
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    const resp = await fetch(url, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  }

  // -----------------------------
  // Navigation & Sheets
  // -----------------------------

  function switchView(viewName) {
    state.activeView = viewName;
    document.querySelectorAll(".view-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `view-${viewName}`);
    });
    document.querySelectorAll("[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-view") === viewName);
    });
  }

  function openCartDrawer() {
    renderCartDrawer();
    document.getElementById("sheetBackdrop").classList.add("open");
    document.getElementById("cartDrawer").classList.add("open");
  }

  function closeOverlays() {
    document.getElementById("sheetBackdrop").classList.remove("open");
    document.getElementById("cartDrawer").classList.remove("open");
    document.getElementById("modalContainer").classList.remove("open");
  }

  function openModal(contentNode) {
    const card = document.getElementById("modalCard");
    card.innerHTML = "";
    card.appendChild(contentNode);
    document.getElementById("sheetBackdrop").classList.add("open");
    document.getElementById("modalContainer").classList.add("open");
  }

  // -----------------------------
  // Cart & Calculations
  // -----------------------------

  function getCartCount() {
    return Object.values(state.cart).reduce((acc, q) => acc + Number(q || 0), 0);
  }

  function updateCartItem(productId, delta) {
    const prod = state.products.find((p) => p.id === productId);
    if (!prod) return;
    const current = Number(state.cart[productId] || 0);
    const next = current + delta;
    if (next <= 0) {
      delete state.cart[productId];
    } else if (next > prod.stock) {
      showToast(`Only ${prod.stock} left in stock for ${prod.name}`);
      return;
    } else {
      state.cart[productId] = Math.min(99, next);
    }
    saveCartDraft();
    renderBadges();
    renderProducts();
    if (document.getElementById("cartDrawer").classList.contains("open")) {
      renderCartDrawer();
    }
  }

  function computeTotals() {
    let subtotal = 0;
    const items = [];
    for (const [pidStr, qty] of Object.entries(state.cart)) {
      const pid = Number(pidStr);
      const prod = state.products.find((p) => p.id === pid);
      if (prod && qty > 0) {
        const clampedQty = Math.min(qty, prod.stock);
        if (clampedQty > 0) {
          const lineTotal = prod.price_paise * clampedQty;
          subtotal += lineTotal;
          items.push({ product: prod, quantity: clampedQty, lineTotal });
        }
      }
    }
    const rewardReady = Boolean(state.customer && state.customer.reward_available);
    const discount = rewardReady && state.applyReward && subtotal > 0 ? Math.round(subtotal * 0.1) : 0;
    const deliveryFee =
      subtotal === 0 || subtotal >= state.settings.free_delivery_threshold_paise
        ? 0
        : state.settings.delivery_fee_paise;
    const total = Math.max(0, subtotal - discount + deliveryFee);
    return { items, subtotal, discount, deliveryFee, total, rewardReady };
  }

  // -----------------------------
  // Renderers
  // -----------------------------

  function renderHeaderAndProfile() {
    const shopName = state.settings.shop_name || "FreshMart.";
    document.getElementById("brandName").textContent = shopName;
    document.getElementById("heroShopName").textContent = shopName;
    document.getElementById("shopTagline").textContent =
      state.settings.shop_tagline || "Neighborhood Organic & Daily Groceries";
    document.getElementById("heroFreeDelivery").textContent = `Free delivery above ${fmtMoney(
      state.settings.free_delivery_threshold_paise
    )}`;

    const shopOpen = state.settings.store_is_open !== false;
    const banner = document.getElementById("storeClosedBanner");
    if (banner) {
      banner.style.display = shopOpen ? "none" : "block";
      document.getElementById("storeClosedMsg").textContent =
        state.settings.store_closed_message || "We are currently closed for the night. Please check back in the morning!";
    }
    const statusDot = document.getElementById("storeStatusDot");
    const statusTxt = document.getElementById("storeStatusText");
    if (statusDot && statusTxt) {
      statusDot.style.background = shopOpen ? "var(--accent-success)" : "var(--accent-danger)";
      statusTxt.textContent = shopOpen ? "Live Stock" : "Shop Closed";
    }

    const cust = state.customer;
    const greeting = cust && cust.name ? `Hello, ${cust.name.split(" ")[0]}` : "Hello, Fresh Today";
    document.getElementById("greetingTitle").textContent = greeting;

    const initials = cust && cust.name ? cust.name.trim()[0].toUpperCase() : "G";
    document.getElementById("profileInitials").textContent = initials;
    document.getElementById("profileDisplayName").textContent =
      cust && cust.name ? cust.name : "Guest Shopper";
    document.getElementById("profileDisplayPhone").textContent =
      cust && cust.phone ? cust.phone : "Tap to link phone";

    // Prefill checkout fields cleanly if empty
    if (cust) {
      const nEl = document.getElementById("checkoutName");
      const pEl = document.getElementById("checkoutPhone");
      const aEl = document.getElementById("checkoutAddress");
      if (!nEl.value && cust.name) nEl.value = cust.name;
      if (!pEl.value && cust.phone) pEl.value = cust.phone;
      if (!aEl.value && cust.address) aEl.value = cust.address;
    }
  }

  function renderBadges() {
    const cartCount = getCartCount();
    document.getElementById("cartBadgeSidebar").textContent = String(cartCount);
    document.getElementById("mobileCartLabel").textContent = `Basket (${cartCount})`;
    document.getElementById("cartDot").hidden = cartCount === 0;

    const activeOrders = state.orders.filter(
      (o) => o.order_status !== "delivered" && o.order_status !== "cancelled"
    ).length;
    const ordersBadge = document.getElementById("activeOrdersBadge");
    ordersBadge.textContent = String(activeOrders);
    ordersBadge.hidden = activeOrders === 0;
  }

  function renderStampWidgets(animateNew = false) {
    const stamps = state.customer ? state.customer.stamps_count : 0;
    const rewardReady = Boolean(state.customer && state.customer.reward_available);
    const totalOrders = state.customer ? state.customer.total_orders : 0;

    document.getElementById("stampNavBadge").textContent = rewardReady ? "10%!" : `${stamps}/5`;
    document.getElementById("ringCenterCount").textContent = `${stamps}/5`;
    document.getElementById("rewardMiniPill").textContent = rewardReady ? "10% Ready!" : `${5 - stamps} to go`;
    document.getElementById("rewardMiniPill").style.color = rewardReady ? "var(--accent-success)" : "var(--ink-primary)";

    const outerCirc = 339.29;
    const innerCirc = 251.32;
    document.getElementById("ringProgress").style.strokeDashoffset = String(outerCirc * (1 - stamps / 5));
    document.getElementById("ringInner").style.strokeDashoffset = String(
      innerCirc * (rewardReady ? 0 : 1 - Math.min(1, stamps / 5) * 0.7)
    );

    document.getElementById("sidebarStampHint").innerHTML = rewardReady
      ? "10% OFF UNLOCKED!<br />Apply in Basket"
      : `${stamps}/5 Stamps Earned<br />5 Orders = 10% OFF`;

    // Stamp Game View
    document.getElementById("stampStatusBadge").textContent = rewardReady
      ? "10% OFF UNLOCKED!"
      : `${stamps} / 5 Stamps`;
    document.getElementById("stampProgressPointer").style.left = `${(stamps / 5) * 100}%`;
    document.getElementById("stampProfilePhone").textContent = state.customer ? state.customer.phone : "Not linked";
    document.getElementById("stampTotalOrders").textContent = String(totalOrders);

    if (rewardReady) {
      document.getElementById("rewardBigText").textContent = "10% READY";
      document.getElementById("rewardVaultSub").textContent =
        "Your 5-stamp card is full! 10% discount is ready to apply on your next checkout.";
      document.getElementById("stampNextMessage").textContent =
        "Reward unlocked! Open your basket to apply 10% OFF automatically.";
    } else {
      document.getElementById("rewardBigText").textContent = "10% OFF";
      document.getElementById("rewardVaultSub").textContent =
        `${5 - stamps} more order${5 - stamps === 1 ? "" : "s"} to unlock 10% off your next basket.`;
      document.getElementById("stampNextMessage").textContent = state.customer
        ? `Great progress! Place ${5 - stamps} more order${5 - stamps === 1 ? "" : "s"} to unlock 10% OFF.`
        : "Link your mobile number or place an order to start your 5-stamp card.";
    }

    const slotsWrap = document.getElementById("stampGameSlots");
    slotsWrap.innerHTML = "";
    for (let i = 1; i <= 5; i += 1) {
      const filled = i <= stamps;
      const isNew = animateNew && filled && i === stamps;
      const slot = el(
        "button",
        {
          type: "button",
          class: `stamp-slot ${filled ? "filled" : ""} ${i === 5 ? "reward-slot" : ""} ${isNew ? "pop" : ""}`,
          onclick: () => {
            slot.classList.remove("pop");
            void slot.offsetWidth;
            slot.classList.add("pop");
            showToast(
              filled
                ? `Stamp #${i} collected!`
                : i === 5
                  ? "5th stamp unlocks 10% OFF your next order!"
                  : `Order #${i} will earn Stamp #${i}`
            );
          },
        },
        [
          el("span", {
            style: "font-size: 20px; font-weight: 700;",
            text: filled ? "✓" : i === 5 ? "10%" : String(i),
          }),
          el("span", {
            style: "font-size: 9px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; opacity: 0.8;",
            text: i === 5 ? "REWARD" : `ORDER ${i}`,
          }),
        ]
      );
      slotsWrap.appendChild(slot);
    }

    if (animateNew && stamps === 5 && state.lastKnownStamps < 5) {
      launchConfetti();
    }
    state.lastKnownStamps = stamps;
  }

  function launchConfetti() {
    const colors = ["#c4e16b", "#141414", "#95c9c3", "#e6a944", "#dfb3cf"];
    for (let i = 0; i < 24; i += 1) {
      const piece = el("div", {
        style: `
          position: fixed;
          left: ${45 + (Math.random() - 0.5) * 40}vw;
          top: 38vh;
          width: 9px;
          height: 9px;
          border-radius: 3px;
          background: ${colors[i % colors.length]};
          z-index: 120;
          pointer-events: none;
          will-change: transform, opacity;
          transition: transform 0.9s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.9s ease;
        `,
      });
      document.body.appendChild(piece);
      requestAnimationFrame(() => {
        const dx = (Math.random() - 0.5) * 280;
        const dy = -120 + Math.random() * 260;
        const rot = Math.random() * 540;
        piece.style.transform = `translate3d(${dx}px, ${dy}px, 0) rotate(${rot}deg)`;
        piece.style.opacity = "0";
      });
      setTimeout(() => piece.remove(), 950);
    }
  }

  function renderCategories() {
    const wrap = document.getElementById("categoryChips");
    wrap.innerHTML = "";
    const list = ["All", ...state.categories];
    list.forEach((cat) => {
      const btn = el("button", {
        class: `chip ${state.selectedCategory === cat ? "active" : ""}`,
        text: cat,
        onclick: () => {
          state.selectedCategory = cat;
          renderCategories();
          renderProducts();
        },
      });
      wrap.appendChild(btn);
    });
  }

  function renderProducts() {
    const grid = document.getElementById("productsGrid");
    grid.innerHTML = "";
    const q = state.searchQuery.trim().toLowerCase();
    const filtered = state.products.filter((p) => {
      const matchCat = state.selectedCategory === "All" || p.category === state.selectedCategory;
      const matchSearch =
        !q ||
        p.name.toLowerCase().includes(q) ||
        p.category.toLowerCase().includes(q) ||
        p.description.toLowerCase().includes(q);
      return matchCat && matchSearch;
    });

    document.getElementById("catalogCountLabel").textContent = `${filtered.length} fresh items available`;

    if (filtered.length === 0) {
      grid.appendChild(
        el("div", {
          class: "bento-card",
          style: "grid-column: 1 / -1; text-align: center; padding: 36px; color: var(--ink-secondary);",
          text: "No groceries match your search. Try another keyword or category.",
        })
      );
      return;
    }

    filtered.forEach((p) => {
      const qty = Number(state.cart[p.id] || 0);
      const outOfStock = p.stock <= 0;

      const media = el("div", { class: "product-media" }, [
        el("img", { src: p.image_url || "/static/images/products/apples.svg", alt: p.name, loading: "lazy" }),
        p.badge ? el("span", { class: "product-badge", text: p.badge }) : null,
        el("span", {
          class: `stock-pill ${p.stock <= 5 ? "low" : ""}`,
          text: outOfStock ? "Out of stock" : `${p.stock} left`,
        }),
      ]);

      const shopOpen = state.settings.store_is_open !== false;
      let actionNode;
      if (!shopOpen) {
        actionNode = el("button", { class: "btn-soft", disabled: true, text: "Closed" });
      } else if (outOfStock) {
        actionNode = el("button", { class: "btn-soft", disabled: true, text: "Sold Out" });
      } else if (qty > 0) {
        actionNode = el("div", { class: "qty-stepper" }, [
          el("button", { type: "button", text: "−", onclick: () => updateCartItem(p.id, -1) }),
          el("span", { class: "tabular", text: String(qty) }),
          el("button", { type: "button", text: "+", onclick: () => updateCartItem(p.id, 1) }),
        ]);
      } else {
        actionNode = el("button", {
          class: "btn-dark",
          style: "padding: 9px 16px; font-size: 12px;",
          text: "Add +",
          onclick: () => updateCartItem(p.id, 1),
        });
      }

      const card = el("article", { class: "product-card" }, [
        el("div", {}, [
          media,
          el("div", { style: "margin-top: 12px;" }, [
            el("div", { class: "card-label", style: "font-size: 10px;", text: p.category }),
            el("h3", { class: "product-title", style: "margin-top: 2px;", text: p.name }),
            el("p", { class: "product-desc", text: p.description }),
          ]),
        ]),
        el("div", { class: "product-footer" }, [
          el("div", {}, [
            el("div", { class: "price-tag tabular", text: fmtMoney(p.price_paise) }),
            el("div", { class: "unit-tag", text: `per ${p.unit}` }),
          ]),
          actionNode,
        ]),
      ]);
      grid.appendChild(card);
    });
  }

  function renderOrders() {
    // 1. Overview checklist card (top right sand card)
    const miniWrap = document.getElementById("overviewOrderList");
    miniWrap.innerHTML = "";
    const recent = state.orders.slice(0, 4);
    if (recent.length === 0) {
      miniWrap.appendChild(
        el("div", {
          class: "task-row",
          style: "justify-content: center; color: var(--ink-secondary); font-size: 13px; padding: 24px 12px;",
          text: "No active orders yet. Pick groceries below!",
        })
      );
    } else {
      recent.forEach((o) => {
        const isOut = o.order_status === "out_for_delivery";
        const isDone = o.order_status === "delivered";
        const row = el(
          "div",
          {
            class: "task-row",
            style: "cursor: pointer;",
            onclick: () => switchView("orders"),
          },
          [
            el("div", { style: "display: flex; align-items: center; gap: 10px; min-width: 0;" }, [
              el("div", {
                style:
                  "width: 34px; height: 34px; border-radius: 50%; background: #141414; color: #c4e16b; font-size: 10px; font-weight: 700; display: flex; align-items: center; justify-content: center; flex-shrink: 0;",
                text: o.order_code.replace("FM-", "#"),
              }),
              el("div", { style: "min-width: 0;" }, [
                el("div", {
                  style: "font-size: 12px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;",
                  text: `${o.order_code} • ${o.items.length} item${o.items.length === 1 ? "" : "s"}`,
                }),
                el("div", {
                  style: "font-size: 11px; color: var(--ink-secondary);",
                  text: isOut ? "Rider is on the way!" : STATUS_LABELS[o.order_status] || o.order_status,
                }),
              ]),
            ]),
            el("span", {
              class: `status-badge status-${o.order_status}`,
              text: isOut ? "Out for Delivery" : isDone ? "✓ Done" : STATUS_LABELS[o.order_status],
            }),
          ]
        );
        miniWrap.appendChild(row);
      });
    }

    // 2. Full Orders View
    const fullWrap = document.getElementById("ordersListContainer");
    fullWrap.innerHTML = "";
    if (state.orders.length === 0) {
      fullWrap.appendChild(
        el("div", { class: "bento-card", style: "text-align: center; padding: 40px;" }, [
          el("div", { style: "font-size: 16px; font-weight: 600;", text: "No orders found for this session" }),
          el("div", {
            style: "font-size: 13px; color: var(--ink-secondary); margin-top: 6px;",
            text: "Place a grocery order or link your mobile number to view your order status and stamp card.",
          }),
          el("button", {
            class: "btn-dark",
            style: "margin-top: 16px;",
            text: "Link Phone Number",
            onclick: openLinkPhoneModal,
          }),
        ])
      );
      return;
    }

    state.orders.forEach((o) => {
      const steps = ["placed", "preparing", "out_for_delivery", "delivered"];
      const activeIdx = steps.indexOf(o.order_status);

      const timeline = el(
        "div",
        { class: "timeline-grid" },
        steps.map((step, idx) => {
          const reached = o.order_status !== "cancelled" && activeIdx >= idx;
          return el(
            "div",
            {
              style: `padding: 8px 10px; border-radius: 12px; font-size: 11px; font-weight: 600; text-align: center; background: ${
                reached ? (step === "out_for_delivery" ? "#dff0d8" : "#141414") : "var(--surface-stone)"
              }; color: ${
                reached ? (step === "out_for_delivery" ? "#21662f" : "#c4e16b") : "var(--ink-secondary)"
              };`,
              text: STATUS_LABELS[step],
            }
          );
        })
      );

      const itemsList = el(
        "div",
        { style: "display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px;" },
        o.items.map((it) =>
          el("span", {
            style: "padding: 5px 11px; border-radius: 999px; background: var(--surface-stone); font-size: 12px;",
            text: `${it.quantity}× ${it.product_name} (${fmtMoney(it.line_total_paise)})`,
          })
        )
      );

      const card = el("div", { class: "bento-card" }, [
        el("div", { style: "display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap;" }, [
          el("div", {}, [
            el("div", { style: "display: flex; align-items: center; gap: 8px; flex-wrap: wrap;" }, [
              el("strong", { style: "font-size: 18px;", text: o.order_code }),
              el("span", { class: `status-badge status-${o.order_status}`, text: STATUS_LABELS[o.order_status] || o.order_status }),
              el("span", {
                class: "status-badge",
                style: "background: var(--surface-cream); color: #5c4200;",
                text: o.payment_method === "razorpay" ? `Razorpay (${o.payment_status})` : `Cash on Delivery`,
              }),
              o.discount_applied
                ? el("span", {
                    class: "status-badge",
                    style: "background: #e2f3d8; color: #1f642c;",
                    text: "10% Stamp Reward Applied",
                  })
                : null,
            ]),
            el("div", {
              style: "font-size: 12px; color: var(--ink-secondary); margin-top: 4px;",
              text: `Deliver to: ${o.customer_address} • Placed ${new Date(o.created_at).toLocaleString()}`,
            }),
          ]),
          el("div", { style: "text-align: right;" }, [
            el("div", { class: "price-tag tabular", text: fmtMoney(o.total_paise) }),
            el("div", {
              style: "font-size: 11px; color: var(--ink-secondary);",
              text: o.order_status === "out_for_delivery" ? "On the way to you" : "Order Total",
            }),
          ]),
        ]),
        itemsList,
        o.special_note
          ? el("div", {
              style: "margin-top: 10px; padding: 9px 12px; border-radius: 12px; background: var(--surface-cream); font-size: 12px;",
              text: `Special Note: ${o.special_note}`,
            })
          : null,
        o.order_status === "cancelled"
          ? el("div", {
              style: "margin-top: 12px; color: var(--accent-danger); font-size: 12px; font-weight: 600;",
              text: "This order was cancelled.",
            })
          : timeline,
      ]);

      fullWrap.appendChild(card);
    });
  }

  function renderCartDrawer() {
    const list = document.getElementById("cartItemsList");
    list.innerHTML = "";
    const { items, subtotal, discount, deliveryFee, total, rewardReady } = computeTotals();

    if (items.length === 0) {
      list.appendChild(
        el("div", {
          class: "bento-card",
          style: "text-align: center; padding: 26px; color: var(--ink-secondary); font-size: 13px;",
          text: "Your basket is empty. Add fresh groceries from the store!",
        })
      );
    } else {
      items.forEach(({ product, quantity, lineTotal }) => {
        const row = el(
          "div",
          {
            class: "bento-card",
            style: "padding: 12px 14px; display: flex; align-items: center; justify-content: space-between; gap: 10px;",
          },
          [
            el("div", { style: "display: flex; align-items: center; gap: 10px; min-width: 0;" }, [
              el("img", {
                src: product.image_url,
                alt: product.name,
                style: "width: 44px; height: 44px; border-radius: 12px; object-fit: cover; flex-shrink: 0;",
              }),
              el("div", { style: "min-width: 0;" }, [
                el("div", {
                  style: "font-size: 13px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;",
                  text: product.name,
                }),
                el("div", {
                  class: "tabular",
                  style: "font-size: 12px; color: var(--ink-secondary);",
                  text: `${fmtMoney(product.price_paise)} × ${quantity} = ${fmtMoney(lineTotal)}`,
                }),
              ]),
            ]),
            el("div", { class: "qty-stepper", style: "padding: 4px 7px;" }, [
              el("button", { type: "button", text: "−", onclick: () => updateCartItem(product.id, -1) }),
              el("span", { class: "tabular", text: String(quantity) }),
              el("button", { type: "button", text: "+", onclick: () => updateCartItem(product.id, 1) }),
            ]),
          ]
        );
        list.appendChild(row);
      });
    }

    const rewardBox = document.getElementById("stampRewardBox");
    rewardBox.style.display = rewardReady ? "block" : "none";
    const rewardSwitch = document.getElementById("applyRewardSwitch");
    rewardSwitch.classList.toggle("on", state.applyReward);

    document.getElementById("sumSubtotal").textContent = fmtMoney(subtotal);
    const discRow = document.getElementById("sumDiscountRow");
    discRow.hidden = discount <= 0;
    document.getElementById("sumDiscount").textContent = `-${fmtMoney(discount)}`;
    document.getElementById("sumDelivery").textContent =
      subtotal > 0 && deliveryFee === 0 ? "FREE" : fmtMoney(deliveryFee);
    document.getElementById("sumTotal").textContent = fmtMoney(total);

    const shopOpen = state.settings.store_is_open !== false;
    const placeBtn = document.getElementById("placeOrderBtn");
    placeBtn.disabled = items.length === 0 || !shopOpen;
    placeBtn.textContent = !shopOpen
      ? "Shop Currently Closed — Orders Paused"
      : items.length === 0
        ? "Basket is Empty"
        : state.paymentMethod === "razorpay"
          ? `Pay ${fmtMoney(total)} via Razorpay`
          : `Place COD Order (${fmtMoney(total)})`;
  }

  // -----------------------------
  // Checkout & Razorpay Flows
  // -----------------------------

  async function handleCheckout() {
    const { items } = computeTotals();
    if (items.length === 0) return;

    const customer_name = document.getElementById("checkoutName").value.trim();
    const customer_phone = document.getElementById("checkoutPhone").value.trim();
    const customer_address = document.getElementById("checkoutAddress").value.trim();
    const special_note = document.getElementById("checkoutNote").value.trim();

    const btn = document.getElementById("placeOrderBtn");
    btn.disabled = true;
    btn.textContent = "Processing...";

    try {
      const payload = {
        customer_name,
        customer_phone,
        customer_address,
        special_note,
        payment_method: state.paymentMethod,
        use_stamp_reward: state.applyReward,
        items: items.map((i) => ({ product_id: i.product.id, quantity: i.quantity })),
      };

      const res = await apiFetch("/api/orders/checkout", {
        method: "POST",
        body: JSON.stringify(payload),
      });

      if (res.status === "confirmed") {
        onOrderConfirmed(res.order, res.customer);
        return;
      }

      if (res.status === "awaiting_payment") {
        if (res.razorpay_mode === "live" && window.Razorpay) {
          openLiveRazorpay(res);
        } else {
          openDemoRazorpaySheet(res);
        }
      }
    } catch (err) {
      showToast(err.message);
    } finally {
      renderCartDrawer();
    }
  }

  function openLiveRazorpay(orderInit) {
    const rzp = new window.Razorpay({
      key: orderInit.razorpay_key_id,
      amount: orderInit.amount_paise,
      currency: orderInit.currency || "INR",
      name: orderInit.shop_name || "FreshMart.",
      description: `Grocery Order ${orderInit.order_code}`,
      order_id: orderInit.razorpay_order_id,
      prefill: orderInit.prefill,
      theme: { color: "#141414" },
      handler: async (response) => {
        try {
          const verified = await apiFetch("/api/orders/verify-payment", {
            method: "POST",
            body: JSON.stringify({
              order_id: orderInit.order_id,
              razorpay_order_id: response.razorpay_order_id,
              razorpay_payment_id: response.razorpay_payment_id,
              razorpay_signature: response.razorpay_signature,
            }),
          });
          onOrderConfirmed(verified.order, verified.customer);
        } catch (err) {
          showToast(err.message);
        }
      },
      modal: {
        ondismiss: () => showToast("Payment cancelled. Order not confirmed."),
      },
    });
    rzp.open();
  }

  function openDemoRazorpaySheet(orderInit) {
    let selectedMode = "UPI (GPay / PhonePe)";
    const modeButtons = ["UPI (GPay / PhonePe)", "Card (Visa / Mastercard)", "Netbanking"].map((m) => {
      const b = el("button", {
        type: "button",
        class: `chip ${m === selectedMode ? "active" : ""}`,
        style: "width: 100%; text-align: left; padding: 12px 14px;",
        text: m,
        onclick: () => {
          selectedMode = m;
          modeButtons.forEach((btn) => btn.classList.toggle("active", btn === b));
        },
      });
      return b;
    });

    const payNowBtn = el("button", {
      class: "btn-dark",
      style: "width: 100%; padding: 13px; margin-top: 10px;",
      text: `Confirm Test Payment (${fmtMoney(orderInit.amount_paise)})`,
      onclick: async () => {
        payNowBtn.disabled = true;
        payNowBtn.textContent = "Verifying with Razorpay...";
        try {
          const verified = await apiFetch("/api/orders/verify-payment", {
            method: "POST",
            body: JSON.stringify({
              order_id: orderInit.order_id,
              razorpay_order_id: orderInit.razorpay_order_id,
              razorpay_payment_id: `pay_demo_${Date.now()}`,
              demo_token: orderInit.demo_token,
            }),
          });
          closeOverlays();
          onOrderConfirmed(verified.order, verified.customer);
        } catch (err) {
          showToast(err.message);
          payNowBtn.disabled = false;
          payNowBtn.textContent = `Confirm Test Payment (${fmtMoney(orderInit.amount_paise)})`;
        }
      },
    });

    const box = el("div", { style: "display: flex; flex-direction: column; gap: 14px;" }, [
      el("div", { style: "display: flex; justify-content: space-between; align-items: center;" }, [
        el("div", {}, [
          el("div", { class: "card-label", text: "Razorpay Free Sandbox Mode" }),
          el("h3", { class: "card-title", text: `${orderInit.shop_name} Checkout` }),
        ]),
        el("button", { class: "icon-square-btn", text: "×", onclick: closeOverlays }),
      ]),
      el("div", { class: "bento-card bento-cream", style: "padding: 14px;" }, [
        el("div", { class: "card-label", text: `Order ${orderInit.order_code}` }),
        el("div", { class: "stat-number tabular", style: "font-size: 28px; margin-top: 4px;", text: fmtMoney(orderInit.amount_paise) }),
        el("div", {
          style: "font-size: 11px; color: var(--ink-secondary); margin-top: 4px;",
          text: "No real money is charged in Demo Mode. Add live Razorpay keys in Admin Settings anytime.",
        }),
      ]),
      el("div", { style: "display: flex; flex-direction: column; gap: 8px;" }, modeButtons),
      payNowBtn,
    ]);

    openModal(box);
  }

  function onOrderConfirmed(order, customer) {
    state.cart = {};
    saveCartDraft();
    document.getElementById("checkoutNote").value = "";
    if (customer) state.customer = customer;
    upsertOrderInState(order);
    closeOverlays();
    renderAll(true);
    connectCustomerStream();
    showToast(`Order ${order.order_code} confirmed! ${order.stamp_earned ? "+1 Stamp earned!" : ""}`);
    switchView("orders");
  }

  function upsertOrderInState(order) {
    const idx = state.orders.findIndex((o) => o.id === order.id);
    if (idx >= 0) state.orders[idx] = order;
    else state.orders.unshift(order);
  }

  // -----------------------------
  // Profile & Lookup Modals
  // -----------------------------

  function openLinkPhoneModal() {
    const phoneInput = el("input", {
      class: "input",
      type: "tel",
      maxlength: "15",
      placeholder: "10-digit mobile number",
      value: state.customer ? state.customer.phone : "",
    });
    const nameInput = el("input", {
      class: "input",
      type: "text",
      maxlength: "80",
      placeholder: "Your name (optional)",
      value: state.customer ? state.customer.name : "",
    });
    const submitBtn = el("button", {
      class: "btn-dark",
      style: "width: 100%; padding: 12px;",
      text: "Load My Stamp Card & Orders",
      onclick: async () => {
        submitBtn.disabled = true;
        try {
          const data = await apiFetch("/api/customer/profile", {
            method: "POST",
            body: JSON.stringify({ phone: phoneInput.value, name: nameInput.value }),
          });
          state.customer = data.customer;
          state.orders = data.orders || [];
          closeOverlays();
          renderAll(false);
          connectCustomerStream();
          showToast("Profile linked! Stamp Card synced.");
        } catch (err) {
          showToast(err.message);
        } finally {
          submitBtn.disabled = false;
        }
      },
    });

    const node = el("div", { style: "display: flex; flex-direction: column; gap: 14px;" }, [
      el("div", { style: "display: flex; justify-content: space-between; align-items: center;" }, [
        el("h3", { class: "card-title", text: "Link Your Phone" }),
        el("button", { class: "icon-square-btn", text: "×", onclick: closeOverlays }),
      ]),
      el("p", {
        style: "margin: 0; font-size: 13px; color: var(--ink-secondary);",
        text: "No password needed. Enter your mobile number to view your 5-order Stamp Card & order status.",
      }),
      el("div", { class: "field" }, [el("label", { text: "Mobile Number" }), phoneInput]),
      el("div", { class: "field" }, [el("label", { text: "Name" }), nameInput]),
      submitBtn,
    ]);
    openModal(node);
  }

  function openLookupModal() {
    const phoneInput = el("input", { class: "input", type: "tel", placeholder: "9876543210" });
    const codeInput = el("input", { class: "input", type: "text", placeholder: "FM-1001" });
    const btn = el("button", {
      class: "btn-dark",
      style: "width: 100%; padding: 12px;",
      text: "Track Order",
      onclick: async () => {
        btn.disabled = true;
        try {
          const data = await apiFetch("/api/customer/lookup-order", {
            method: "POST",
            body: JSON.stringify({ phone: phoneInput.value, order_code: codeInput.value }),
          });
          if (data.customer) state.customer = data.customer;
          state.orders = data.orders || [];
          closeOverlays();
          renderAll(false);
          connectCustomerStream();
          switchView("orders");
          showToast("Order loaded!");
        } catch (err) {
          showToast(err.message);
        } finally {
          btn.disabled = false;
        }
      },
    });

    openModal(
      el("div", { style: "display: flex; flex-direction: column; gap: 14px;" }, [
        el("div", { style: "display: flex; justify-content: space-between; align-items: center;" }, [
          el("h3", { class: "card-title", text: "Track Order by ID" }),
          el("button", { class: "icon-square-btn", text: "×", onclick: closeOverlays }),
        ]),
        el("div", { class: "field" }, [el("label", { text: "Mobile Number" }), phoneInput]),
        el("div", { class: "field" }, [el("label", { text: "Order ID" }), codeInput]),
        btn,
      ])
    );
  }

  // -----------------------------
  // Live SSE / Serverless Polling
  // -----------------------------

  let storePollTimer = null;

  function startStorePolling() {
    if (storePollTimer) return;
    storePollTimer = setInterval(async () => {
      if (document.visibilityState !== "visible") return;
      try {
        const data = await apiFetch("/api/store/bootstrap");
        const prevStatuses = new Map(state.orders.map((o) => [o.id, o.order_status]));
        let orderChanged = false;
        (data.orders || []).forEach((o) => {
          const prev = prevStatuses.get(o.id);
          if (prev && prev !== o.order_status) {
            orderChanged = true;
            showToast(`${o.order_code}: ${STATUS_LABELS[o.order_status] || o.order_status}`);
          }
        });
        state.products = data.products || state.products;
        state.settings = data.settings || state.settings;
        if (data.customer) state.customer = data.customer;
        state.orders = data.orders || [];
        renderAll(orderChanged);
        if (document.getElementById("cartDrawer").classList.contains("open")) {
          renderCartDrawer();
        }
      } catch {
        /* retry next tick */
      }
    }, 4000);
  }

  function connectStoreStream() {
    if (state.realtimeMode === "poll") {
      startStorePolling();
      return;
    }
    if (state.storeStream) state.storeStream.close();
    const es = new EventSource("/api/store/stream");
    es.addEventListener("stock_updated", (ev) => {
      const data = JSON.parse(ev.data);
      if (Array.isArray(data.products)) {
        state.products = data.products;
        renderProducts();
        if (document.getElementById("cartDrawer").classList.contains("open")) {
          renderCartDrawer();
        }
      }
    });
    es.addEventListener("settings_updated", (ev) => {
      const data = JSON.parse(ev.data);
      if (data.settings) {
        state.settings = data.settings;
        renderHeaderAndProfile();
        renderProducts();
      }
    });
    es.onerror = () => {
      startStorePolling();
    };
    state.storeStream = es;
  }

  function connectCustomerStream() {
    if (state.realtimeMode === "poll") {
      startStorePolling();
      return;
    }
    if (state.customerStream) state.customerStream.close();
    if (!state.customer || !state.customer.phone) return;
    const es = new EventSource("/api/customer/orders/stream");
    es.addEventListener("order_updated", (ev) => {
      const data = JSON.parse(ev.data);
      if (data.order) {
        upsertOrderInState(data.order);
        const label = STATUS_LABELS[data.order.order_status] || data.order.order_status;
        showToast(`${data.order.order_code}: ${label}`);
      }
      if (data.customer) {
        state.customer = data.customer;
      }
      renderAll(true);
    });
    state.customerStream = es;
  }

  function renderAll(animateStamp = false) {
    renderHeaderAndProfile();
    renderBadges();
    renderStampWidgets(animateStamp);
    renderCategories();
    renderProducts();
    renderOrders();
  }

  async function init() {
    // Wire static navigation & controls
    document.querySelectorAll("[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
    });

    document.getElementById("openCartSidebarBtn").addEventListener("click", openCartDrawer);
    document.getElementById("openCartHeaderBtn").addEventListener("click", openCartDrawer);
    document.getElementById("mobileCartBtn").addEventListener("click", openCartDrawer);
    document.getElementById("closeCartBtn").addEventListener("click", closeOverlays);
    document.getElementById("sheetBackdrop").addEventListener("click", closeOverlays);

    document.getElementById("sidebarStampBtn").addEventListener("click", () => switchView("stamps"));
    document.getElementById("goStampsMiniBtn").addEventListener("click", () => switchView("stamps"));
    document.getElementById("viewAllOrdersMiniBtn").addEventListener("click", () => switchView("orders"));
    document.getElementById("stampShopCtaBtn").addEventListener("click", () => switchView("store"));
    document.getElementById("heroOrderNowBtn").addEventListener("click", () => {
      document.getElementById("productsGrid").scrollIntoView({ behavior: "smooth" });
    });

    document.getElementById("sidebarProfileBtn").addEventListener("click", openLinkPhoneModal);
    document.getElementById("stampLinkPhoneBtn").addEventListener("click", openLinkPhoneModal);
    document.getElementById("linkPhoneOrdersBtn").addEventListener("click", openLinkPhoneModal);
    document.getElementById("trackOrderHeaderBtn").addEventListener("click", openLookupModal);
    document.getElementById("lookupOrderBtn").addEventListener("click", openLookupModal);

    document.getElementById("searchInput").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      if (state.activeView !== "store") switchView("store");
      renderProducts();
    });

    document.getElementById("applyRewardSwitch").addEventListener("click", () => {
      state.applyReward = !state.applyReward;
      renderCartDrawer();
    });

    document.getElementById("payOptRazorpay").addEventListener("click", () => {
      state.paymentMethod = "razorpay";
      document.getElementById("payOptRazorpay").classList.add("active");
      document.getElementById("payOptCod").classList.remove("active");
      renderCartDrawer();
    });

    document.getElementById("payOptCod").addEventListener("click", () => {
      state.paymentMethod = "cod";
      document.getElementById("payOptCod").classList.add("active");
      document.getElementById("payOptRazorpay").classList.remove("active");
      renderCartDrawer();
    });

    document.getElementById("placeOrderBtn").addEventListener("click", handleCheckout);

    try {
      const data = await apiFetch("/api/store/bootstrap");
      state.csrfToken = data.csrf_token;
      state.realtimeMode = data.realtime_mode || "sse";
      state.settings = data.settings;
      state.categories = data.categories || [];
      state.products = data.products || [];
      state.customer = data.customer;
      state.orders = data.orders || [];
      state.lastKnownStamps = state.customer ? state.customer.stamps_count : 0;

      renderAll(false);
      connectStoreStream();
      connectCustomerStream();
    } catch (err) {
      showToast(err.message);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
