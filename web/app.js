(() => {
  "use strict";

  const config = window.MESA_CONFIG || {};
  let session = window.MESA_SESSION || null;
  let idToken = null;
  const byId = (id) => document.getElementById(id);
  const views = ["overview", "profile", "requests", "pay", "money", "activity", "merchant", "sales", "agents", "passport", "observatory", "settings"];
  let ownedNeeds = [];
  let personalVerified = false, personalBlocked = false, personalReference = null, personalLoading = false;
  let personalRows = [], personalAutoBusy = false, personalAutoNext = 0;
  const personalReconciling = new Set();
  let consentOffers = [];
  let consentOperationId = "";
  let healthState = "unknown";
  document.body.classList.toggle("is-guest", !session);

  function apiBase() {
    return typeof config.apiBaseUrl === "string" ? config.apiBaseUrl.replace(/\/$/, "") : "";
  }


  function authConfigReady() {
    return Boolean(config.cognitoHostedUiUrl && config.userPoolClientId && config.redirectUri && config.logoutUri);
  }
  function base64Url(bytes) {
    let binary = "";
    bytes.forEach((value) => { binary += String.fromCharCode(value); });
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  async function sha256(value) {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
    return base64Url(new Uint8Array(digest));
  }
  function randomVerifier() {
    const bytes = new Uint8Array(48);
    crypto.getRandomValues(bytes);
    return base64Url(bytes);
  }
  async function beginSignIn() {
    if (!authConfigReady()) throw new Error("Cognito Hosted UI settings are incomplete in web/config.js.");
    const verifier = randomVerifier();
    const state = randomVerifier();
    sessionStorage.setItem("mesa.pkce.verifier", verifier);
    sessionStorage.setItem("mesa.oauth.state", state);
    const url = new URL("/oauth2/authorize", config.cognitoHostedUiUrl);
    url.search = new URLSearchParams({
      response_type: "code", client_id: config.userPoolClientId,
      redirect_uri: config.redirectUri,
      scope: (config.oauthScopes || ["openid", "email"]).join(" "),
      code_challenge_method: "S256", code_challenge: await sha256(verifier), state
    }).toString();
    window.location.assign(url.toString());
  }
  async function completeSignInCallback() {
    const query = new URLSearchParams(window.location.search);
    const code = query.get("code");
    if (!code) return;
    const returnedState = query.get("state") || "";
    const expectedState = sessionStorage.getItem("mesa.oauth.state") || "";
    const verifier = sessionStorage.getItem("mesa.pkce.verifier") || "";
    sessionStorage.removeItem("mesa.oauth.state");
    sessionStorage.removeItem("mesa.pkce.verifier");
    if (!expectedState || returnedState !== expectedState || !verifier) throw new Error("Cognito sign-in state validation failed. Start sign-in again.");
    const response = await fetch(new URL("/oauth2/token", config.cognitoHostedUiUrl), {
      method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "authorization_code", client_id: config.userPoolClientId,
        code, redirect_uri: config.redirectUri, code_verifier: verifier
      })
    });
    const payload = await response.json();
    if (!response.ok || typeof payload.id_token !== "string") throw new Error("Cognito could not complete the sign-in exchange.");
    idToken = payload.id_token;
    session = { getIdToken: async () => idToken };
    window.MESA_SESSION = session;
    window.history.replaceState({}, document.title, config.redirectUri);
  }
  async function signOut() {
    idToken = null; session = null; window.MESA_SESSION = null;
    if (!authConfigReady()) { updateActionAvailability(); return; }
    const url = new URL("/logout", config.cognitoHostedUiUrl);
    url.search = new URLSearchParams({ client_id: config.userPoolClientId, logout_uri: config.logoutUri }).toString();
    window.location.assign(url.toString());
  }

  async function accessToken() {
    if (!session || typeof session.getIdToken !== "function") return null;
    try {
      const token = await session.getIdToken();
      return typeof token === "string" && token.length ? token : null;
    } catch {
      return null;
    }
  }

  function setConnection(state, title, copy) {
    const dot = byId("connection-dot");
    dot.classList.toggle("is-good", state === "connected");
    dot.classList.toggle("is-bad", state === "error");
    byId("connection-title").textContent = title;
    byId("connection-copy").textContent = copy;
    healthState = state;
    updateActionAvailability();
  }

  function assignedRoles() {
    try {
      if (session && typeof session.getActor === "function") {
        const actor = session.getActor();
        if (actor && Array.isArray(actor.roles)) return actor.roles.filter((role) => ["buyer", "merchant_owner"].includes(role));
      }
      if (!idToken) return [];
      const encoded = idToken.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
      const claims = JSON.parse(atob(encoded + "=".repeat((4 - encoded.length % 4) % 4)));
      const groups = claims["cognito:groups"] || [];
      const roles = ["buyer", "merchant_owner"].filter((role) => groups.includes(role === "buyer" ? "buyers" : "merchant_owners"));
      return roles.length ? roles : ["buyer"];
    } catch { return []; }
  }

  function refreshActingAsControl() {
    const roles = assignedRoles();
    const wrap = byId("acting-as-wrap");
    const select = byId("acting-as");
    if (!wrap || !select) return;
    wrap.hidden = roles.length < 2;
    select.replaceChildren();
    roles.forEach((role) => {
      const option = document.createElement("option");
      option.value = role;
      option.textContent = role === "buyer" ? "Buyer" : "Merchant owner";
      select.append(option);
    });
  }

  function updateActionAvailability() {
    document.body.classList.toggle("is-guest", !session);
    refreshActingAsControl();
    const ready = Boolean(apiBase() && session && typeof session.getIdToken === "function");
    byId("submit-request").disabled = !ready;
    if (byId("search-products")) byId("search-products").disabled = !ready;
    byId("load-passport").disabled = !ready;
    byId("upload-evidence").disabled = !ready;
    byId("refresh-needs").disabled = !ready;
    byId("publish-public-button").disabled = !ready;
    byId("assess-catalog").disabled = !ready;
    byId("confirm-offer").disabled = !ready;
    byId("authorize-account").disabled = !ready;
    byId("create-payment-qr").disabled = !ready;
    byId("save-connection").disabled = !ready;
    byId("refresh-connections").disabled = !ready;
    byId("profile-save").disabled = !ready;
    const vendor = ready && assignedRoles().includes("merchant_owner");
    document.querySelectorAll("[data-vendor-only]").forEach(node => {node.hidden = !vendor;});
    byId("save-connection").disabled = !vendor;

    byId("sign-in").hidden = Boolean(session);
    byId("sign-in").disabled = !authConfigReady();
    byId("guest-sign-in").disabled = !authConfigReady();
    byId("sign-out").hidden = !session;
    byId("request-lock").textContent = ready ? "Authenticated actions are enabled" : "Sign-in and API connection required";
    if (!apiBase()) {
      setReadiness("Awaiting deployment", "The API address has not been configured for this frontend.");
    } else if (!session) {
      setReadiness("Awaiting participant sign-in", "The API is configured, but no authenticated participant session is available.");
    } else {
      setReadiness("Authenticated participant", "Owner-scoped needs and operations are available through the configured API.");
    }
  }

  function setReadiness(title, copy) {
    byId("readiness-title").textContent = title;
    byId("readiness-copy").textContent = copy;
  }

  function routeForView(name) {
    return name === "overview" ? "" : views.includes(name) ? name : "";
  }

  function viewFromLocation() {
    const route = window.location.hash.replace(/^#\/?/, "").split(/[/?]/)[0].toLowerCase();
    const aliases = { home: "overview", overview: "overview", requests: "requests", request: "requests", merchant: "merchant", passport: "passport", observatory: "observatory", settings: "settings", connections: "settings" };
    return aliases[route] || (views.includes(route) ? route : "overview");
  }

  function showView(name, options = {}) {
    if (!views.includes(name)) return;
    if (["merchant","sales"].includes(name) && !assignedRoles().includes("merchant_owner")) name = "overview";
    views.forEach((view) => {
      const section = byId("view-" + view);
      if (!section) return;
      const active = view === name;
      section.hidden = !active;
      section.classList.toggle("is-visible", active);
    });
    document.querySelectorAll("[data-view]").forEach((button) => {
      button.classList.toggle("is-active", button.dataset.view === name);
    });
    const labels = {overview:"Overview",profile:"My Profile",requests:"Find & Purchase",pay:"Pay",money:"Request Money",activity:"Activity & Receipts",merchant:"Your Stores",sales:"Your Sales",agents:"Your Agents",passport:"Reality Passports",observatory:"Observatory",settings:"Settings"};
    byId("breadcrumb-current").textContent = labels[name];
    if (options.syncUrl !== false) {
      const route = routeForView(name);
      const next = window.location.pathname + (route ? "#" + route : window.location.search ? window.location.search : "");
      if (window.location.pathname + window.location.hash !== next) window.history.pushState({ mesaView: name }, "", next);
    }
    if (name === "observatory") loadObservatory();
    if (name === "profile") {loadProfile();loadPersonal();}
    if (name === "money" || name === "activity") loadPersonal();
    if (name === "pay" || name === "activity") renderParticipantActivity();
    if (name === "agents") {renderAgentChoices();loadAgents();}
    if (name === "sales") loadSales();
    if (name === "merchant") refreshConnections();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function feedback(id, message, kind) {
    const node = byId(id);
    node.textContent = message;
    node.classList.remove("is-error", "is-success");
    if (kind) node.classList.add(kind);
  }

  function toast(message) {
    const node = byId("toast");
    node.textContent = message;
    node.classList.add("is-visible");
    window.setTimeout(() => node.classList.remove("is-visible"), 3200);
  }

  async function requestJson(path, options = {}) {
    const token = await accessToken();
    if (!apiBase()) throw new Error("The MESA API is not configured for this published environment. An administrator must publish the environment settings.");
    if (!token) throw new Error("A signed-in MESA participant session is required.");
    const response = await fetch(apiBase() + path, {
      ...options,
      headers: {
        "Accept": "application/json",
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        "Authorization": token,
        ...(options.headers || {})
      }
    });
    const raw = await response.text();
    let payload = {};
    try { payload = raw ? JSON.parse(raw) : {}; } catch { payload = { message: raw }; }
    if (!response.ok) {
      const message = typeof payload.error === "string" ? payload.error : "The request could not be completed.";
      throw new Error(humanLabel(message) + (typeof payload.detail === "string" ? " — " + payload.detail : "") + " (HTTP " + response.status + ")");
    }
    return payload;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function downloadPrivateFile(name, text, type) {
    const url = URL.createObjectURL(new Blob([text], {type}));
    const a = document.createElement("a");
    a.href = url; a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function passportTimeline(data) {
    const panel = element("section", "mesa-timeline");
    panel.append(element("div", "eyebrow", "REALITY CHAIN / RECORDED SEQUENCE"));
    panel.append(element("h3", "", "How this operation unfolded."));
    panel.append(element("p", "need-meta", "Recorded chain order · timestamps and provenance supplied by MESA. Missing steps are not invented."));
    const events = Array.isArray(data.events) ? data.events : [];
    const list = element("ol", "mesa-timeline-list");
    events.forEach((event, index) => {
      const item = element("li", "mesa-timeline-item");
      const marker = element("span", "mesa-timeline-index", String(index + 1).padStart(2, "0"));
      const content = element("div", "mesa-timeline-content");
      const label = String(event.event_type || "Unreported event").replaceAll("_", " ").toLowerCase();
      content.append(element("div", "mesa-timeline-time", event.occurred_at || "Time not reported"));
      content.append(element("h4", "", label.charAt(0).toUpperCase() + label.slice(1)));
      content.append(element("span", "state-pill state-pill-muted", event.epistemic_status || "NOT_REPORTED"));
      if (event.source_reference) content.append(element("p", "need-meta", "Source · " + event.source_reference));
      if (event.event_hash) content.append(element("p", "mesa-timeline-hash", "Digest · " + event.event_hash));
      item.append(marker, content); list.append(item);
    });
    if (events.length) panel.append(list);
    else panel.append(element("p", "need-meta", "No reconstructable events returned."));
    const diag = data.completeness_diagnostics || {};
    panel.append(element("p", "need-meta", "Chain integrity: " + (data.event_chain_status || "NOT_REPORTED") + " · Evidence completeness: " + (diag.completeness_status || "NOT_ASSESSED")));
    const state = data.state || {};
    const next = element("div", "mesa-next-steps");
    next.append(element("h4", "", "Commercial checkpoints"));
    const checks = [
      ["Merchant-confirmed offer", (data.offers || []).some(x => x.offer_status === "CONFIRMED_BY_MERCHANT") ? "RECORDED" : "NOT_OBSERVED"],
      ["Buyer authorization", (data.buyer_authorizations || []).length ? "RECORDED · check validity" : "NOT_OBSERVED"],
      ["Merchant payment consent", (data.merchant_account_consent || {}).consent_id ? "RECORDED · check validity" : "NOT_OBSERVED"],
      ["Pey connection", data.merchant_payment_connection_status || "NOT_OBSERVED"],
      ["Payment", state.payment_status || "NOT_OBSERVED"],
      ["Fulfillment", state.fulfillment_status || "NOT_OBSERVED"]
    ];
    checks.forEach(([label, status]) => {
      const row = element("div", "mesa-checkpoint");
      row.append(element("span", "", label), element("strong", "", status)); next.append(row);
    });
    panel.append(next);
    return panel;
  }

  function renderCodiInstrument(root, instrument, expiry) {
    if (!instrument || !instrument.qr_id || !instrument.qr_string) return;
    const panel = element("section", "mesa-codi");
    panel.append(element("div", "eyebrow", "CoDi / PAYMENT REQUEST"));
    panel.append(element("h3", "", "Pay with your banking app."));
    panel.append(element("p", "need-meta", "Provider-issued payment request. This is not a settlement receipt."));
    if (expiry && Number.isFinite(expiry)) panel.append(element("p", "need-meta", "Valid until " + new Date(expiry).toLocaleString()));
    const rawImage = typeof instrument.qr_image_base64 === "string" ? instrument.qr_image_base64 : "";
    const prefix = "data:image/png;base64,";
    const supplied = rawImage.startsWith(prefix) ? rawImage.slice(prefix.length) : rawImage;
    if (supplied.length <= 120000 && /^iVBORw0KGgo[A-Za-z0-9+/=]+$/.test(supplied)) {
      const image = document.createElement("img"); image.className = "mesa-codi-qr";
      image.alt = "CoDi payment QR issued by Pey"; image.src = "data:image/png;base64," + supplied; panel.append(image);
    } else panel.append(element("p", "need-meta", "No usable QR image was returned by Pey. The original payment payload can be copied."));
    const copy = element("button", "button button-secondary", "Copy CoDi payload");
    copy.type = "button"; copy.addEventListener("click", async () => {
      if (expiry && Date.now() >= expiry) { copy.disabled = true; copy.textContent = "Payment request expired"; return; }
      try { await navigator.clipboard.writeText(instrument.qr_string); copy.textContent = "Copied"; }
      catch { copy.textContent = "Clipboard unavailable"; }
    }); panel.append(copy);
    if (expiry && Number.isFinite(expiry)) {
      const expire = () => {
        if (Date.now() >= expiry) { panel.replaceChildren(element("p", "need-meta", "Payment request expired. Reconcile before issuing another QR.")); }
      };
      setTimeout(expire, Math.max(0, expiry - Date.now()));
    }
    root.append(panel);
  }

  function renderPassport(data) {
    const root = byId("passport-result");
    root.replaceChildren();
    root.hidden = false;
    const title = element("h2", "", "Operation passport");
    root.append(title);
    const id = data.operation_id || data.operationId || byId("operation-id").value.trim();
    root.append(element("div", "passport-meta", "OPERATION · " + id));
    byId("catalog-operation-id").value = id;
    byId("offer-operation-id").value = id;
    byId("qr-operation-id").value = id;
    ["qr-authorization-id", "qr-consent-id", "qr-concept", "qr-reference"].forEach((field) => { byId(field).value = ""; });
    ["consent-merchant-id", "consent-id", "bank-account-id", "declared-legal-name"].forEach((field) => { byId(field).value = ""; });
    ["offer-source-reference", "offer-description", "offer-quantity", "offer-amount", "offer-expires", "offer-idempotency"].forEach((field) => { byId(field).value = ""; });
    const activeAuthorization = (data.buyer_authorizations || []).find((item) =>
      !(data.buyer_authorization_revocations || []).some((revocation) => revocation.authorization_id === item.authorization_id)
      && (!item.expires_at || new Date(item.expires_at) > new Date())
    );
    if (activeAuthorization) byId("qr-authorization-id").value = activeAuthorization.authorization_id;
    const activeConsent = data.merchant_account_consent && data.merchant_account_consent.consent_id
      && !(data.merchant_account_consent_revocation && data.merchant_account_consent_revocation.revocation_id)
      ? data.merchant_account_consent : null;
    if (activeConsent) {
      byId("qr-consent-id").value = activeConsent.consent_id;
      byId("consent-merchant-id").value = activeConsent.merchant_id || "";
      byId("consent-id").value = activeConsent.consent_id;
      byId("bank-account-id").value = activeConsent.bank_account_id || "";
      byId("declared-legal-name").value = activeConsent.declared_legal_name || "";
    } else if (data.state && data.state.merchant_id) {
      byId("consent-merchant-id").value = data.state.merchant_id;
      if (!byId("consent-id").value) byId("consent-id").value = "mesa-consent-" + id.slice(0, 24);
    }
    const proposal = data.agent_proposal || {};
    if (proposal.offer) {
      const offer = proposal.offer;
      byId("offer-operation-id").value = offer.operation_id || id;
      byId("offer-source-reference").value = offer.source_reference || "";
      byId("offer-description").value = offer.description || "";
      byId("offer-quantity").value = String(offer.quantity || "");
      byId("offer-amount").value = offer.amount || "";
      byId("offer-currency").value = offer.currency || "MXN";
      const expiry = new Date(offer.expires_at);
      if (!Number.isNaN(expiry.getTime())) byId("offer-expires").value = new Date(expiry.getTime() - expiry.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
      byId("offer-idempotency").value = offer.idempotency_reference || "";
      byId("qr-concept").value = (offer.description || "").slice(0, 100);
    }
    const paymentProposal = proposal.payment || {};
    consentOperationId = id;
    consentOffers = (data.offers || []).filter(offer=>offer.offer_status==="CONFIRMED_BY_MERCHANT" && Date.parse(offer.expires_at)>Date.now());
    const consentSelect=byId("consent-offer"); consentSelect.replaceChildren(element("option","","Choose a confirmed offer")); consentSelect.firstChild.value="";
    for(const offer of consentOffers){const option=element("option","",offer.description+" · "+offer.amount+" "+offer.currency);option.value=offer.offer_id;consentSelect.append(option);}
    byId("consent-scope").textContent="Choose the exact offer before granting account consent.";
    const formReady = Boolean(apiBase() && session && typeof session.getIdToken === "function");
    byId("confirm-offer").disabled = !formReady || !proposal.offer;
    byId("authorize-account").disabled = true;
    const paymentConnectionStatus = data.merchant_payment_connection_status || "UNKNOWN";
    const paymentConnectionReady = ["CONNECTED", "NOT_OBSERVED"].includes(paymentConnectionStatus);
    byId("create-payment-qr").disabled = !formReady || !paymentProposal.buyer_authorization_id || !paymentProposal.merchant_account_consent_id || !paymentConnectionReady;
    if (paymentProposal.buyer_authorization_id) byId("qr-authorization-id").value = paymentProposal.buyer_authorization_id;
    if (paymentProposal.merchant_account_consent_id) byId("qr-consent-id").value = paymentProposal.merchant_account_consent_id;
    if (paymentProposal.payment_concept) byId("qr-concept").value = paymentProposal.payment_concept;
    if (paymentProposal.payment_reference) byId("qr-reference").value = paymentProposal.payment_reference;
    if (paymentProposal.merchant_id) byId("consent-merchant-id").value = paymentProposal.merchant_id;
    if (paymentProposal.bank_account_id) byId("bank-account-id").value = paymentProposal.bank_account_id;
    if (paymentProposal.merchant_legal_name) byId("declared-legal-name").value = paymentProposal.merchant_legal_name;

    const grid = element("div", "passport-grid");
    const observedState = data.state || {};
    const values = [
      ["OPERATION STATUS", observedState.operation_status || "NOT_REPORTED"],
      ["PAYMENT STATUS", observedState.payment_status || "NOT_OBSERVED"],
      ["FULFILLMENT STATUS", observedState.fulfillment_status || "NOT_OBSERVED"],
      ["EPISTEMIC STATUS", observedState.epistemic_status || "NOT_REPORTED"],
      ["EVENT COUNT", Array.isArray(data.events) ? data.events.length : "NOT_REPORTED"],
      ["CHAIN VALIDATION", data.event_chain_status || "NOT_REPORTED"],
      ["MERCHANT PEY CONNECTION", data.merchant_payment_connection_status || "NOT_OBSERVED"]
    ];
    values.forEach(([label, value]) => {
      const cell = element("div", "passport-cell");
      cell.append(element("small", "", label), element("strong", "", value));
      grid.append(cell);
    });
    root.append(grid);
    const timeline = passportTimeline(data);
    root.append(timeline);
    const exports = element("div", "mesa-export-actions");
    const json = element("button", "button button-secondary", "Export private record · JSON");
    json.type = "button"; json.addEventListener("click", () => {
      const record = JSON.parse(JSON.stringify(data));
      if (record.payment_intent) {
        delete record.payment_intent.qr_string; delete record.payment_intent.qr_image_base64;
      }
      downloadPrivateFile("mesa-passport-" + id + ".json", JSON.stringify(record, null, 2), "application/json");
    });
    const html = element("button", "button button-secondary", "Export timeline · HTML");
    html.type = "button"; html.addEventListener("click", () => {
      const documentExport = document.implementation.createHTMLDocument("MESA · Reality Passport");
      const style = documentExport.createElement("style");
      style.textContent = "body{font:15px/1.55 system-ui,sans-serif;color:#17191c;background:#f6f5f1;max-width:860px;margin:48px auto;padding:28px}h1{font-size:44px;letter-spacing:-2px}h3{font-size:26px}ol{list-style:none;padding:0}li{border-left:2px solid #2457d6;padding:0 0 22px 22px;margin-left:12px}h4{margin:5px 0}.mesa-timeline-time,.eyebrow,.mesa-timeline-hash{font:12px/1.6 monospace;color:#66707a;overflow-wrap:anywhere}.mesa-checkpoint{display:flex;justify-content:space-between;gap:12px;border-top:1px solid #d9dde1;padding:10px 0}.state-pill{font-size:12px;color:#2457d6}@media print{body{background:white;margin:0}li{break-inside:avoid}}";
      documentExport.head.append(style);
      documentExport.body.append(element("h1", "", "MESA / Reality Passport"), element("p", "", "Operation · " + id), element("p", "", "Private export · " + new Date().toISOString()), timeline.cloneNode(true), element("p", "", "A valid hash chain establishes record integrity, not independent truth or settlement. This export is not a payment receipt."));
      downloadPrivateFile("mesa-timeline-" + id + ".html", "<!doctype html>\n" + documentExport.documentElement.outerHTML, "text/html");
    });
    exports.append(html, json); root.append(exports);
    const intent = data.payment_intent || {};
    const expires = Date.parse(observedState.qr_created_at || "") + Number(intent.expiration_seconds) * 1000;
    if (intent.intent_status === "QR_CREATED" && observedState.payment_status === "PENDING" && Number.isFinite(expires) && Date.now() < expires) renderCodiInstrument(root, intent, expires);

    if (Array.isArray(data.offers) && data.offers.length) {
      root.append(element("h3", "passport-section-title", "Merchant-confirmed offers"));
      data.offers.forEach((offer) => {
        const offerCard = element("article", "need-card");
        offerCard.append(element("h3", "", offer.description + " · " + offer.amount + " " + offer.currency));
        offerCard.append(element("p", "need-meta", "Merchant " + offer.merchant_id + " · " + offer.offer_status + " · expires " + offer.expires_at));
        const existing = (data.buyer_authorizations || []).find((authorization) => authorization.offer_id === offer.offer_id);
        if (existing) {
          offerCard.append(element("p", "form-feedback is-success", "Buyer authorization recorded · " + existing.authorization_id));
        } else if (offer.offer_status === "CONFIRMED_BY_MERCHANT") {
          const authForm = element("form", "need-actions");
          const purpose = document.createElement("input");
          purpose.placeholder = "Purpose of this authorization";
          purpose.required = true;
          const expiry = document.createElement("input");
          expiry.type = "datetime-local";
          expiry.required = true;
          const submit = element("button", "button button-primary", "Authorize exact offer");
          submit.type = "submit";
          authForm.append(purpose, expiry, submit);
          authForm.addEventListener("submit", async (event) => {
            event.preventDefault();
            const expiresAt = new Date(expiry.value);
            if (Number.isNaN(expiresAt.getTime()) || expiresAt <= new Date()) {
              feedback("passport-feedback", "Authorization expiry must be a valid future date and time.", "is-error");
              return;
            }
            submit.disabled = true;
            try {
              const result = await requestJson("/operations/" + encodeURIComponent(id) + "/offers/" + encodeURIComponent(offer.offer_id) + "/authorizations", {
                method: "POST",
                body: JSON.stringify({ purpose: purpose.value.trim(), expires_at: expiresAt.toISOString() })
              });
              const issuance = result.qr_issuance || {};
              feedback("passport-feedback", "Authorization recorded · CoDi: " + (issuance.status || "NOT_REPORTED") + ". No settlement is implied.", "is-success");
              await loadPassport(id);
            } catch (error) {
              feedback("passport-feedback", error.message, "is-error");
            } finally {
              submit.disabled = false;
            }
          });
          offerCard.append(authForm);
        }
        root.append(offerCard);
      });
    }

    if (proposal.field_provenance) {
      const provenance = element("details", "agent-passport-card");
      provenance.append(element("summary", "", "Agent-prepared form fields · inspect provenance"));
      Object.entries(proposal.field_provenance).forEach(([field, source]) => {
        provenance.append(element("p", "need-meta", field + " ← " + source));
      });
      provenance.append(element("p", "need-meta", proposal.human_confirmation_required ? "Human confirmation required · no action executed" : "Authority state not reported"));
      root.append(provenance);
    }

    if (Array.isArray(data.payments) && data.payments.length) {
      root.append(element("h3", "passport-section-title", "Observed payment records"));
      data.payments.forEach((payment) => {
        const card = element("article", "need-card");
        card.append(element("h3", "", payment.amount + " " + payment.currency + " · " + payment.status));
        card.append(element("p", "need-meta", payment.payment_method + " · " + payment.classification + " · " + payment.observed_at + " · " + payment.epistemic_status));
        root.append(card);
      });
    }

    if (Array.isArray(data.financial_evidence) && data.financial_evidence.length) {
      root.append(element("h3", "passport-section-title", "Financial evidence · three levels"));
      data.financial_evidence.forEach((record) => {
        const card = element("article", "need-card");
        card.append(element("h3", "", "Level " + record.evidence_level + " · " + record.evidence_type));
        card.append(element("p", "need-meta", record.evidence_status + " · recorded " + record.recorded_at));
        const details = element("details", "agent-passport-card");
        details.append(element("summary", "", "Inspect private evidence metadata"));
        details.append(element("pre", "need-meta", JSON.stringify(record.evidence || {}, null, 2)));
        card.append(details); root.append(card);
      });
    }
    if (Array.isArray(data.agent_executions) && data.agent_executions.length) {
      root.append(element("h3", "passport-section-title", "Agent passport inspector"));
      const grouped = new Map();
      data.agent_executions.forEach((execution) => {
        const key = execution.agent_id || "agent-not-reported";
        if (!grouped.has(key)) grouped.set(key, []);
        grouped.get(key).push(execution);
      });
      if (Array.isArray(data.agent_handoffs) && data.agent_handoffs.length) {
        const handoffs = element("details", "agent-passport-card");
        handoffs.append(element("summary", "", "Agent handoffs · " + data.agent_handoffs.length));
        data.agent_handoffs.forEach((handoff) => {
          handoffs.append(element("p", "need-meta", (handoff.from_agent || "Unknown") + " → " + (handoff.to_agent || "Unknown") + " · " + (handoff.created_at || "Timestamp not reported") + " · " + (handoff.reason || "Reason not reported")));
        });
        root.append(handoffs);
      }
      if (Array.isArray(data.agent_runs) && data.agent_runs.length) {
        const runs = element("details", "agent-passport-card");
        runs.append(element("summary", "", "Agent run records · " + data.agent_runs.length));
        data.agent_runs.forEach((run) => {
          runs.append(element("p", "need-meta", run.run_id + " · " + run.status + " · initiated by " + (run.initiated_by_role || "role not reported") + " · " + (run.recorded_at || "timestamp not reported")));
        });
        root.append(runs);
      }
      grouped.forEach((executions, agentId) => {
        const card = element("details", "agent-passport-card");
        const latest = executions[executions.length - 1];
        card.append(element("summary", "", agentId + " · " + (latest.agent_responsibility || "Responsibility not reported")));
        executions.forEach((execution) => {
          const block = element("div", "agent-execution");
          block.append(element("strong", "", (execution.agent_version || "Version not reported") + " · " + (execution.status || "Status not reported")));
          block.append(element("p", "need-meta", "Agent role · " + (execution.agent_id || "Not reported") + " · Responsibility · " + (execution.agent_responsibility || "Not reported")));
          block.append(element("p", "need-meta", "Model · " + [execution.provider, execution.model, execution.model_version].filter(Boolean).join(" / ")));
          block.append(element("p", "need-meta", "Executed · " + (execution.executed_at || "Timestamp not reported") + " · Run · " + (execution.run_id || "Not reported")));
          block.append(element("p", "need-meta", "Prompt SHA-256 · " + (execution.prompt_sha256 || "Not reported") + " · Response SHA-256 · " + (execution.response_sha256 || "Not reported")));
          if (execution.prompt_snapshot) block.append(element("pre", "agent-snapshot", "Observed inputs / prompt snapshot\\n" + execution.prompt_snapshot));
          if (execution.response_snapshot) block.append(element("pre", "agent-snapshot", "Model response snapshot\\n" + execution.response_snapshot));
          if (execution.output_json) block.append(element("pre", "agent-snapshot", "Structured output\\n" + execution.output_json));
          block.append(element("p", "need-meta", "Tool / MCP calls · NOT_REPORTED_BY_CURRENT_RUNTIME · no tool execution is asserted by this record."));
          block.append(element("p", "need-meta", "Evidence linkage · operation-level passport and run ID; per-execution evidence IDs are not separately persisted by this runtime."));
          card.append(block);
        });
        root.append(card);
      });
    }

    if (Array.isArray(data.evidence_records) && data.evidence_records.length) {
      root.append(element("h3", "passport-section-title", "Uploaded evidence"));
      data.evidence_records.forEach((record) => {
        root.append(element("p", "need-meta", record.evidence_id + " · " + record.media_type + " · " + record.sha256));
      });
    }

    if (Array.isArray(data.fulfillment_receipts) && data.fulfillment_receipts.length) {
      root.append(element("h3", "passport-section-title", "Fulfillment and buyer verification"));
      data.fulfillment_receipts.forEach((receipt) => {
        const card = element("article", "need-card");
        card.append(element("h3", "", "Fulfillment · " + receipt.fulfillment_id));
        card.append(element("p", "need-meta", "Provider status · " + receipt.provider_status + " · Verification · " + receipt.verification_status));
        if (receipt.provider_status === "FULFILLED" && receipt.verification_status !== "VERIFIED") {
          const form = element("form", "need-actions");
          const evidenceId = document.createElement("input");
          evidenceId.placeholder = "Evidence ID uploaded by this buyer";
          evidenceId.required = true;
          const confirm = element("button", "button button-primary", "Confirm delivery with evidence");
          confirm.type = "submit";
          form.append(evidenceId, confirm);
          form.addEventListener("submit", async (event) => {
            event.preventDefault();
            confirm.disabled = true;
            try {
              await requestJson("/operations/" + encodeURIComponent(id) + "/fulfillment/" + encodeURIComponent(receipt.fulfillment_id) + "/confirm", {
                method: "POST", body: JSON.stringify({ evidence_reference: evidenceId.value.trim() })
              });
              feedback("passport-feedback", "Buyer delivery confirmation persisted against the provider's fulfillment report and uploaded evidence.", "is-success");
              await loadPassport(id);
            } catch (error) { feedback("passport-feedback", error.message, "is-error"); }
            finally { confirm.disabled = false; }
          });
          card.append(form);
        }
        root.append(card);
      });
    }

    const details = element("details", "passport-json");
    const summary = element("summary", "", "Inspect complete returned record");
    const pre = element("pre", "", JSON.stringify(data, null, 2));
    details.append(summary, pre);
    root.append(details);
  }

  document.querySelectorAll("[data-view]").forEach((button) => {
    button.addEventListener("click", () => showView(button.dataset.view));
  });
  document.querySelectorAll("[data-go]").forEach((button) => {
    button.addEventListener("click", () => showView(button.dataset.go));
  });
  window.addEventListener("popstate", () => showView(viewFromLocation(), { syncUrl: false }));
  window.addEventListener("hashchange", () => showView(viewFromLocation(), { syncUrl: false }));


  byId("search-products").addEventListener("click", async () => {
    const button = byId("search-products");
    const query = byId("item-query").value.trim();
    const storeUrls = byId("woocommerce-store-url").value.split(/\n|,/).map(s => s.trim()).filter(Boolean);
    if (storeUrls.length > 3) { feedback("product-search-results", "Enter at most three WooCommerce store URLs.", "is-error"); return; }
    if (!query) {
      feedback("product-search-results", "Write the product you want to find first.", "is-error");
      return;
    }
    button.disabled = true;
    button.textContent = "Searching live catalogs…";
    feedback("product-search-results", "Querying Shopify Global Catalog" + (storeUrls.length ? " and " + storeUrls.length + " supplied WooCommerce store(s)." : "."), "");
    try {
      const data = await requestJson("/catalog/search", {
        method: "POST",
        body: JSON.stringify({
          query, store_urls: storeUrls, country: "MX", limit: 10,
          preferences: byId("item-preferences").value.trim() || undefined,
          preference_mode: byId("preference-mode").value
        })
      });
      const root = byId("product-search-results");
      root.replaceChildren();
      const heading = element("strong", "", data.epistemic_status === "OBSERVED" ? "Live source responses received" : "No source response confirmed");
      root.append(heading);
      if (byId("item-preferences").value.trim()) {
        const preferenceNotice = data.declared_preferences && data.declared_preferences.value
          ? "Preference declared (" + data.declared_preferences.mode + "): " + data.declared_preferences.value +
            ". Evaluation: " + (data.declared_preferences.evaluation || "NOT_VERIFIED") +
            ". MESA does not claim a match without supporting product attributes."
          : "Preference entered, but this API response did not confirm that it received or evaluated it. Treat every result as unverified; no preference guarantee is active yet.";
        root.append(element("p", "need-meta", preferenceNotice));
      }
      (data.results || []).forEach((entry) => {
        const section = element("section", "need-card");
        section.append(element("h3", "", entry.provider === "shopify_global_catalog" ? "Shopify · Global Catalog" : "WooCommerce · " + entry.store));
        if (entry.provider === "shopify_global_catalog" && Array.isArray(entry.candidates)) {
          section.append(renderCandidates(entry.candidates));
          if (entry.unverified_candidates_excluded) section.append(element("p","need-meta","Required preferences excluded unverified variants."));
          root.append(section); return;
        }
        if (entry.unverified_candidates_excluded) {
          section.append(element("p", "need-meta", "REQUIRED PREFERENCE: no Shopify products are shown as eligible. The current Shopify response does not expose normalized attributes that MESA can verify against your requirement."));
          root.append(section);
          return;
        }
        if (entry.preference_evaluation === "NOT_VERIFIED" && data.declared_preferences && data.declared_preferences.value) {
          section.append(element("p", "need-meta", "SOURCE CHECK: NOT VERIFIED — Shopify product attributes are not yet normalized for preference matching."));
        } else if (data.declared_preferences && data.declared_preferences.value && entry.provider === "woocommerce_store_api") {
          section.append(element("p", "need-meta", "SOURCE CHECK: WooCommerce candidates are checked against product-facing attributes."));
        }
        if (entry.unverified_candidates_count) {
          section.append(element("p", "need-meta", entry.unverified_candidates_count +
            " WooCommerce candidates were excluded because the required preference could not be verified in source fields."));
        }
        let payload = entry.products || entry.result || entry;
        if (entry.provider === "shopify_global_catalog" && entry.result && Array.isArray(entry.result.content)) {
          const textPart = entry.result.content.find((part) => part && part.type === "text" && typeof part.text === "string");
          if (textPart) {
            try { payload = JSON.parse(textPart.text); } catch { payload = textPart.text; }
          }
        }
        if (entry.provider === "woocommerce_store_api" && Array.isArray(entry.products)) {
          entry.products.forEach((product) => {
            const card = element("article", "need-card");
            card.append(element("strong", "", product.name || "Unnamed product"));
            const unit = Number(product.currency_minor_unit);
            const amount = Number(product.price_minor);
            const price = Number.isFinite(amount) && Number.isInteger(unit) ? (amount / Math.pow(10, unit)).toFixed(unit) + " " + (product.currency_code || "") : "Price not reported";
            card.append(element("p", "need-meta", price + " · Availability: " + (product.stock_status || "NOT_REPORTED")));
            if (data.declared_preferences && data.declared_preferences.value) {
              card.append(element("p", "need-meta", product.preference_evaluation === "MATCHED"
                ? "SOURCE CHECK: MATCHED · every declared phrase appears in returned product fields."
                : "SOURCE CHECK: NOT VERIFIED · do not treat as a confirmed match."));
            }
            if (product.permalink) {
              const link = element("a", "text-button", "Open source product ↗");
              link.href = product.permalink; link.target = "_blank"; link.rel = "noopener noreferrer";
              card.append(link);
            }
            section.append(card);
          });
          if (!entry.products.length) section.append(element("p", "need-meta", "No matching published products returned by this store."));
        } else {
          const pre = element("pre", "need-meta", typeof payload === "string" ? payload : JSON.stringify(payload, null, 2));
          pre.style.whiteSpace = "pre-wrap";
          pre.style.overflowWrap = "anywhere";
          section.append(pre);
        }
        root.append(section);
      });
      (data.errors || []).forEach((error) => root.append(element("p", "form-feedback is-error", error.provider + ": " + error.error)));
      if (!(data.results || []).length && !(data.errors || []).length) root.append(element("p", "need-meta", "No products were returned."));
      root.append(element("p", "need-meta", "Shopify coverage: global catalog. WooCommerce coverage: " + data.coverage.woocommerce + ". No purchase or payment was authorized."));
    } catch (error) {
      feedback("product-search-results", error.message, "is-error");
    } finally {
      button.disabled = false;
      button.textContent = "Search live products ↗";
    }
  });

  const preferenceDefaultsKey = "mesa.preferenceDefaults.v1";
  try {
    const saved = JSON.parse(localStorage.getItem(preferenceDefaultsKey) || "null");
    if (saved && typeof saved.preferences === "string") {
      byId("item-preferences").value = saved.preferences;
      byId("preference-mode").value = saved.preference_mode === "REQUIRED" ? "REQUIRED" : "PREFERRED";
      byId("remember-preferences").checked = true;
    }
  } catch { /* Invalid local defaults are ignored. */ }
  function persistPreferenceDefaults() {
    if (!byId("remember-preferences").checked) return;
    localStorage.setItem(preferenceDefaultsKey, JSON.stringify({
      preferences: byId("item-preferences").value.trim(),
      preference_mode: byId("preference-mode").value
    }));
  }
  byId("remember-preferences").addEventListener("change", () => {
    if (byId("remember-preferences").checked) persistPreferenceDefaults();
    else localStorage.removeItem(preferenceDefaultsKey);
  });
  byId("item-preferences").addEventListener("input", persistPreferenceDefaults);
  byId("preference-mode").addEventListener("change", persistPreferenceDefaults);

  byId("request-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = byId("submit-request");
    if (button.disabled) return;
    const form = new FormData(event.currentTarget);
    const payload = {
      description: String(form.get("item_query") || "").trim(),
      quantity: Number(form.get("quantity")),
      unit: String(form.get("unit") || "").trim(),
      currency: String(form.get("currency") || "MXN"),
      criticality: String(form.get("criticality") || "YELLOW"),
      acting_as: (assignedRoles().length ? (assignedRoles().length > 1 ? byId("acting-as").value : assignedRoles()[0]) : undefined),
      maximum_unit_price: String(form.get("maximum_unit_price") || "").trim() || undefined,
      preferences: String(form.get("preferences") || "").trim() || undefined,
      preference_mode: String(form.get("preference_mode") || "PREFERRED")
    };
    if (!payload.description || !payload.unit || !Number.isInteger(payload.quantity) || payload.quantity < 1 || payload.quantity > 100000) {
      feedback("request-feedback", "Enter a description, unit and whole-number quantity from 1 to 100,000.", "is-error");
      return;
    }
    button.disabled = true;
    button.textContent = "Recording request…";
    feedback("request-feedback", "Sending your declaration to MESA.", "");
    try {
      const result = await requestJson("/needs", { method: "POST", body: JSON.stringify(payload) });
      if (!result.need_id) throw new Error("The API response did not include a need ID.");
      feedback("request-feedback", "Need durably recorded · " + result.criticality + " · DECLARED.", "is-success");
      toast("Need recorded: " + result.need_id);
      byId("request-form").reset();
      await refreshNeeds();
      showView("overview");
    } catch (error) {
      feedback("request-feedback", error.message, "is-error");
    } finally {
      button.textContent = "Create need →";
      updateActionAvailability();
    }
  });


  const humanEvent = {
    NEED_CREATED: "Request registered", REQUEST_CREATED: "Purchase request registered",
    NEED_CRITICALITY_CHANGED: "Priority changed", RESEARCH_STARTED: "Research started",
    SUPPLIER_DISCOVERY_RETURNED: "Live catalog results recorded", AGENT_RUN_RECORDED: "AI coordination recorded",
    NEED_SEARCH_RESULT_RECORDED: "Search outcome recorded"
  };
  function humanLabel(value) {
    const s = String(value || "Not reported");
    return s.replaceAll("_", " ").toLowerCase().replace(/^./, x => x.toUpperCase());
  }
  function moneyMinor(amount, currency) {
    if (!Number.isSafeInteger(amount) || !/^[A-Z]{3}$/.test(currency || "")) return "Price not reported";
    try {
      const formatter = new Intl.NumberFormat("en", {style:"currency",currency,currencyDisplay:"code"});
      return formatter.format(amount / Math.pow(10,formatter.resolvedOptions().maximumFractionDigits));
    } catch { return "Price not reported"; }
  }
  function sourceLink(label, url) {
    try {
      const parsed = new URL(url);
      if (parsed.protocol !== "https:" || parsed.username || parsed.password) return null;
      const a = element("a","text-button",label); a.href = parsed.href; a.target="_blank"; a.rel="noopener noreferrer"; return a;
    } catch { return null; }
  }
  function renderCandidates(candidates) {
    const grid = element("div","mesa-catalog-grid");
    if (!candidates.length) { grid.append(element("p","need-meta","No eligible variants returned.")); return grid; }
    for (const item of candidates) {
      const card = element("article","mesa-product-card");
      if (typeof item.image_url === "string" && item.image_url.startsWith("https://cdn.shopify.com/")) {
        const image = document.createElement("img"); image.src=item.image_url; image.alt=item.title || "Catalog product"; image.loading="lazy"; image.referrerPolicy="no-referrer"; card.append(image);
      }
      const body=element("div","mesa-product-body");
      body.append(element("div","eyebrow",item.merchant || "Merchant not reported"),element("h4","",item.title || "Product"),element("strong","mesa-price",moneyMinor(item.price_minor,item.currency)));
      body.append(element("p","need-meta",item.available === true ? "Available in source catalog" : item.available === false ? "Unavailable" : "Availability not confirmed"));
      if (item.options?.length) body.append(element("p","need-meta",item.options.map(o=>o.name+": "+o.label).join(" · ")));
      if (item.matched_preferences?.length) body.append(element("p","mesa-match","Matches: "+item.matched_preferences.join(", ")));
      if (item.unverified_preferences?.length) body.append(element("p","need-meta","Not verified: "+item.unverified_preferences.join(", ")));
      const shipping = (item.shipping || []).map(s=>s.title+": "+moneyMinor(s.amount_minor,s.currency));
      body.append(element("p","need-meta",shipping.length ? "Shipping estimate · "+shipping.join(" / ") : "Shipping cost not reported"));
      body.append(element("p","need-meta","CoDi acceptance not verified · final price and merchant offer pending."));
      const link=sourceLink("View source product ↗",item.product_url); if(link)body.append(link);
      card.append(body);grid.append(card);
    }
    return grid;
  }
  function renderNeedHistory(history) {
    const root=element("section","mesa-history");
    const linked=history.linked_operation || {};
    const runs=[...(history.agent_runs || []),...(linked.agent_runs || [])];
    root.append(element("div","eyebrow","REQUEST HISTORY"),element("h3","",history.need?.description || "Request"),element("p","need-meta","Priority: "+(history.need?.criticality || "Not reported")+" · "+humanLabel(history.need?.search_status)));
    root.append(element("p","need-meta","Need record integrity: "+humanLabel(history.chain_status)+" · Linked operation: "+humanLabel(linked.event_chain_status)+" · "+runs.length+" recorded AI run(s)"));
    const events=[...(history.events || []),...(linked.events || [])].sort((a,b)=>String(a.occurred_at).localeCompare(String(b.occurred_at)));
    const list=element("ol","mesa-timeline-list");
    events.forEach((event,index)=>{
      const item=element("li","mesa-timeline-item"), content=element("div","mesa-timeline-content"), p=event.payload || {};
      content.append(element("div","mesa-timeline-time",event.occurred_at ? new Date(event.occurred_at).toLocaleString() : "Time unknown"),element("h4","",humanEvent[event.event_type] || humanLabel(event.event_type)));
      if(event.event_type==="NEED_CRITICALITY_CHANGED")content.append(element("p","",p.previous_criticality+" → "+p.criticality));
      if(event.event_type==="SUPPLIER_DISCOVERY_RETURNED")content.append(element("p","",String((p.candidates || []).length)+" recorded variants; "+String((p.errors || []).length)+" source errors."));
      if(event.event_type==="AGENT_RUN_RECORDED")content.append(element("p","",humanLabel(p.status)));
      content.append(element("span","state-pill state-pill-muted",humanLabel(event.epistemic_status)));
      item.append(element("span","mesa-timeline-index",String(index+1).padStart(2,"0")),content);list.append(item);
    });
    root.append(list);
    const discoveries=events.filter(e=>e.event_type==="SUPPLIER_DISCOVERY_RETURNED");
    if(discoveries.length){const last=discoveries[discoveries.length-1].payload || {};root.append(element("h4","","Latest catalog results"),renderCandidates(last.candidates || []));for(const error of last.errors || [])root.append(element("p","need-meta",error.provider+": "+error.error));}
    if(!runs.length)root.append(element("p","need-meta","No AI agent execution has been recorded. Catalog search and AI coordination are separate."));
    for(const run of runs)root.append(element("p","need-meta","AI coordination · "+humanLabel(run.status)+" · "+(run.recorded_at || "Time not reported")));
    const tech=element("details","passport-json");tech.append(element("summary","","Technical record"),element("pre","",JSON.stringify(history,null,2)));root.append(tech);
    return root;
  }

  function renderNeeds(needs) {
    const root = byId("needs-list");
    root.replaceChildren();
    if (!needs.length) {
      root.append(element("p", "empty-note", "No needs have been recorded for this account."));
      return;
    }
    needs.forEach((need) => {
      const card = element("article", "need-card");
      const head = element("div", "need-card-head");
      const identity = element("div", "");
      identity.append(element("h3", "", need.description || "Undescribed need"));
      const identityDetails=element("details","mesa-id-details"); identityDetails.append(element("summary","","Reference"),element("small","","NEED · "+need.need_id)); identity.append(identityDetails);
      const state = element("div", "need-state");
      state.append(element("span", "state-pill " + (need.criticality === "RED" ? "state-pill-red" : need.criticality === "ORANGE" ? "state-pill-amber" : "state-pill-muted"), need.criticality));
      state.append(element("span", "state-pill state-pill-muted", need.need_status + " · SEARCH " + need.search_status));
      head.append(identity, state);
      card.append(head);
      card.append(element("p", "need-meta", String(need.quantity) + " " + need.unit + (need.currency ? " · " + need.currency : "") + (need.maximum_unit_price ? " · max/unit " + need.maximum_unit_price : "") + " · " + (need.coordination_lane || "LANE NOT REPORTED")));
      if (need.preferences) card.append(element("p", "need-meta",
        (need.preference_mode === "REQUIRED" ? "MUST HAVE · " : "PREFERRED · ") + need.preferences));
      const navigation=element("div","mesa-need-navigation");
      if (need.operation_id) {
        const linked = element("button", "button button-secondary", "Open operation passport");
        linked.type = "button";
        linked.addEventListener("click", async () => {
          byId("operation-id").value = need.operation_id;
          showView("passport");
          await loadPassport(need.operation_id);
        });
        navigation.append(linked);
      }
      const historyButton = element("button", "button button-secondary", "View activity & evidence");
      historyButton.type = "button";
      const historyPanel = element("div", "need-history");
      historyButton.addEventListener("click", async () => {
        historyButton.disabled = true;
        try {
          const history = await requestJson("/needs/" + encodeURIComponent(need.need_id) + "/passport", { method: "GET" });
          historyPanel.replaceChildren(renderNeedHistory(history));
        } catch (error) {
          historyPanel.replaceChildren(element("p", "form-feedback is-error", error.message));
        } finally { historyButton.disabled = false; }
      });
      navigation.append(historyButton); card.append(navigation, historyPanel);
      if (need.search_deadline_at) card.append(element("p", "need-deadline", "RED deadline: " + need.search_deadline_at + " · " + need.search_sla_status));
      const actions = element("div", "need-actions");
      const needIsOpen = need.need_status === "OPEN";
      const coordinate = element("button", "button button-primary", "Coordinate with agents");
      coordinate.type = "button";
      coordinate.disabled = !needIsOpen;
      coordinate.addEventListener("click", async () => {
        coordinate.disabled = true;
        coordinate.textContent = "Coordinating…";
        try {
          const result = await requestJson("/needs/" + encodeURIComponent(need.need_id) + "/coordinate", { method: "POST", body: "{}" });
          const output = result.final_output || {};
          feedback("needs-feedback", humanLabel(result.run_status) + " · " + (output.summary || "No summary returned") + (result.supplier_search_performed ? "" : " · No live supplier search was performed."), result.run_status === "COMPLETED" ? "is-success" : "");
          historyButton.click();
        } catch (error) {
          feedback("needs-feedback", error.message, "is-error");
        } finally {
          coordinate.disabled = false;
          coordinate.textContent = "Coordinate with agents";
        }
      });
      const priority = document.createElement("select");
      priority.disabled = !needIsOpen;
      priority.setAttribute("aria-label", "Change need priority");
      ["RED", "ORANGE", "YELLOW"].forEach((value) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = value;
        option.selected = value === need.criticality;
        priority.append(option);
      });
      const updatePriority = element("button", "button button-secondary", "Update priority");
      updatePriority.type = "button";
      updatePriority.disabled = !needIsOpen;
      updatePriority.addEventListener("click", async () => {
        updatePriority.disabled = true;
        try {
          await requestJson("/needs/" + encodeURIComponent(need.need_id) + "/criticality", { method: "PATCH", body: JSON.stringify({ criticality: priority.value }) });
          await refreshNeeds();
        } catch (error) {
          feedback("needs-feedback", error.message, "is-error");
        } finally {
          updatePriority.disabled = false;
        }
      });
      actions.append(coordinate, priority, updatePriority);
      const searchResult = document.createElement("select");
      searchResult.disabled = !needIsOpen || need.search_status !== "IN_PROGRESS";
      searchResult.setAttribute("aria-label", "Search outcome");
      [["FOUND", "Found"], ["NOT_FOUND", "Not found"], ["BLOCKED", "Blocked"]].forEach(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        searchResult.append(option);
      });
      const searchEvidence = document.createElement("input");
      searchEvidence.placeholder = "Human search attestation reference";
      searchEvidence.disabled = !needIsOpen || need.search_status !== "IN_PROGRESS";
      searchEvidence.setAttribute("aria-label", "Search evidence reference");
      const recordSearch = element("button", "button button-secondary", "Record search result");
      recordSearch.type = "button";
      recordSearch.disabled = !needIsOpen || need.search_status !== "IN_PROGRESS";
      recordSearch.addEventListener("click", async () => {
        if (!searchEvidence.value.trim()) {
          feedback("needs-feedback", "An evidence reference is required.", "is-error");
          return;
        }
        recordSearch.disabled = true;
        try {
          await requestJson("/needs/" + encodeURIComponent(need.need_id) + "/search-result", { method: "POST", body: JSON.stringify({ result: searchResult.value, evidence_reference: searchEvidence.value.trim() }) });
          await refreshNeeds();
        } catch (error) {
          feedback("needs-feedback", error.message, "is-error");
        } finally {
          recordSearch.disabled = false;
        }
      });
      actions.append(searchResult, searchEvidence, recordSearch);
      const completionEvidence = document.createElement("input");
      completionEvidence.placeholder = "Human closure evidence reference";
      completionEvidence.disabled = !needIsOpen;
      completionEvidence.setAttribute("aria-label", "Completion evidence reference");
      const complete = element("button", "button button-secondary", "Close need with reference");
      complete.type = "button";
      complete.disabled = !needIsOpen;
      complete.addEventListener("click", async () => {
        if (!completionEvidence.value.trim()) {
          feedback("needs-feedback", "Completion evidence reference is required.", "is-error");
          return;
        }
        complete.disabled = true;
        try {
          await requestJson("/needs/" + encodeURIComponent(need.need_id) + "/completion", { method: "POST", body: JSON.stringify({ evidence_reference: completionEvidence.value.trim() }) });
          await refreshNeeds();
        } catch (error) {
          feedback("needs-feedback", error.message, "is-error");
        } finally {
          complete.disabled = false;
        }
      });
      actions.append(completionEvidence, complete);
      card.append(actions);
      root.append(card);
    });
  }

  async function refreshNeeds() {
    if (!apiBase() || !session) return;
    const root = byId("needs-list");
    root.setAttribute("aria-busy", "true");
    try {
      const result = await requestJson("/needs", { method: "GET" });
      ownedNeeds = Array.isArray(result.needs) ? result.needs : [];
      renderNeeds(ownedNeeds); renderParticipantActivity(); renderAgentChoices();
      if(!byId("view-agents").hidden)loadAgents();
    } catch (error) {
      root.replaceChildren(element("p", "empty-note is-error", error.message));
    } finally {
      root.removeAttribute("aria-busy");
    }
  }

  byId("refresh-needs").addEventListener("click", refreshNeeds);
  byId("sign-in").addEventListener("click", async () => {
    try { await beginSignIn(); } catch (error) { toast(error.message); }
  });
  byId("sign-out").addEventListener("click", signOut);
  byId("guest-sign-in").addEventListener("click", () => byId("sign-in").click());


  byId("catalog-assessment-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const operationId = byId("catalog-operation-id").value.trim();
    if (!operationId) return;
    const button = byId("assess-catalog"); button.disabled = true;
    try {
      const result = await requestJson("/operations/" + encodeURIComponent(operationId) + "/catalog-assessments", { method: "POST", body: "{}" });
      feedback("merchant-feedback", "Catalog assessment returned · " + (result.status || "status not reported") + " · " + (result.observation_count ?? "observation count not reported") + " observations. No offer, reservation or payment was created.", "is-success");
    } catch (error) { feedback("merchant-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });

  function renderConnections(connections) {
    const root = byId("connection-list");
    root.replaceChildren();
    if (!connections.length) {
      root.append(element("p", "empty-note", "No saved connections are registered for this merchant account."));
      return;
    }
    connections.forEach((connection) => {
      const card = element("article", "need-card");
      card.append(element("h3", "", connection.provider + " · " + connection.connection_id));
      card.append(element("p", "need-meta", "Status · " + connection.connection_status));
      card.append(element("p", "need-meta", "Secure reference · " + (connection.secret_reference || "Not reported")));
      card.append(element("p", "need-meta", "Saved · " + (connection.created_at || "Not reported")));
      if (connection.provider === "pey" && connection.connection_status !== "REVOKED") {
        const verify = element("button", "button button-secondary", "Verify Pey account");
        verify.type = "button";
        verify.addEventListener("click", async () => {
          verify.disabled = true;
          try {
            const result = await requestJson("/connectors/verify", { method: "POST", body: JSON.stringify({
              provider: "pey", connection_id: connection.connection_id
            }) });
            feedback("settings-feedback", "Pey account verified from provider read-back · " + result.codi_status + ".", "is-success");
            await refreshConnections();
          } catch (error) {
            feedback("settings-feedback", error.message, "is-error");
            verify.disabled = false;
          }
        });
        card.append(verify);
      } else if (["shopify", "woocommerce"].includes(connection.provider) && connection.connection_status !== "CONNECTED") {
        card.append(element("p", "need-meta", "Verification occurs when a real catalog assessment succeeds."));
      } else if (connection.provider === "mcp") {
        card.append(element("p", "need-meta", "MCP verification requires an actual external handshake; no connection is assumed."));
      }
      if (connection.connection_status !== "REVOKED") {
        const revoke = element("button", "button button-secondary", "Revoke connection");
        revoke.type = "button";
        revoke.addEventListener("click", async () => {
          revoke.disabled = true;
          try {
            await requestJson("/connectors/revoke", { method: "POST", body: JSON.stringify({
              provider: connection.provider, connection_id: connection.connection_id
            }) });
            feedback("settings-feedback", "Connection revoked. Its credentials remain in the vault but the registered connector is disabled.", "is-success");
            await refreshConnections();
          } catch (error) {
            feedback("settings-feedback", error.message, "is-error");
            revoke.disabled = false;
          }
        });
        card.append(revoke);
      }
      root.append(card);
    });
  }

  async function refreshConnections() {
    try {
      const data = await requestJson("/connectors", { method: "GET" });
      renderConnections(data.connections || []);
      const stores=byId("stores-summary"); stores.replaceChildren();
      const registered=(data.connections || []).filter(x=>["shopify","woocommerce"].includes(x.provider));
      stores.append(element("h2","","Connected stores · "+registered.length));
      for(const store of registered){const card=element("article","need-card");card.append(element("h3","",store.connection_id || "Store"),element("p","need-meta",humanLabel(store.provider)+" · "+humanLabel(store.connection_status)));const link=sourceLink("Visit store",store.store_url);if(link)card.append(link);stores.append(card);}
      if(!registered.length)stores.append(element("p","need-meta","No store registrations returned. Connect an authorized store in Settings."));
    } catch (error) {
      feedback("settings-feedback", error.message, "is-error");
    }
  }

  byId("connection-settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const provider = byId("connection-provider").value;
    const credentials = provider === "iot"
      ? { bearer_token: byId("connection-api-key").value.trim(), device_secret: byId("connection-api-secret").value.trim() }
      : { api_key: byId("connection-api-key").value.trim() };
    if (provider !== "iot" && byId("connection-api-secret").value.trim()) credentials.api_secret = byId("connection-api-secret").value.trim();
    if (byId("connection-extra").value.trim()) credentials.additional_credential = byId("connection-extra").value.trim();
    if (byId("connection-bank-account-id").value.trim()) credentials.bank_account_id = byId("connection-bank-account-id").value.trim();
    if (byId("connection-legal-name").value.trim()) credentials.declared_legal_name = byId("connection-legal-name").value.trim();
    const payload = {
      provider, connection_id: byId("connection-id").value.trim(),
      store_url: byId("connection-store-url").value.trim(),
      server_url: byId("connection-server-url").value.trim(),
      webhook_url: provider === "iot" ? byId("connection-server-url").value.trim() : "",
      scopes: Array.from(document.querySelectorAll("#connection-scopes input:checked")).map((input) => input.value),
      credentials, human_consent_confirmed: byId("connection-consent").checked
    };
    const button = byId("save-connection"); button.disabled = true;
    try {
      const result = await requestJson("/connectors/credentials", { method: "POST", body: JSON.stringify(payload) });
      byId("connection-api-key").value = "";
      byId("connection-api-secret").value = "";
      byId("connection-extra").value = "";
      byId("connection-bank-account-id").value = "";
      byId("connection-legal-name").value = "";
      byId("connection-consent").checked = false;
      feedback("settings-feedback", "Credentials saved in Secrets Manager. Status: " + result.connection_status + ". Provider verification has not yet been performed.", "is-success");
      await refreshConnections();
    } catch (error) { feedback("settings-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });
  byId("refresh-connections").addEventListener("click", refreshConnections);

  byId("merchant-offer-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const operationId = byId("offer-operation-id").value.trim();
    const expiresValue = byId("offer-expires").value;
    if (!operationId || !expiresValue) return;
    const expiresAt = new Date(expiresValue);
    if (Number.isNaN(expiresAt.getTime()) || expiresAt <= new Date()) {
      feedback("merchant-feedback", "Offer expiry must be a valid future date and time.", "is-error");
      return;
    }
    const payload = {
      source_reference: byId("offer-source-reference").value.trim(),
      description: byId("offer-description").value.trim(),
      quantity: Number(byId("offer-quantity").value),
      amount: byId("offer-amount").value.trim(),
      currency: byId("offer-currency").value,
      expires_at: expiresAt.toISOString(),
      idempotency_key: byId("offer-idempotency").value.trim()
    };
    if (!Number.isInteger(payload.quantity) || payload.quantity < 1 || !payload.source_reference || !payload.description || !payload.amount || !payload.idempotency_key) {
      feedback("merchant-feedback", "Complete all offer fields with a valid positive quantity.", "is-error");
      return;
    }
    const button = byId("confirm-offer"); button.disabled = true;
    try {
      const result = await requestJson("/operations/" + encodeURIComponent(operationId) + "/offers", { method: "POST", body: JSON.stringify(payload) });
      feedback("merchant-feedback", "Merchant offer durably recorded · " + result.status + " · " + result.amount + " " + result.currency + ". Buyer authorization is still required.", "is-success");
    } catch (error) { feedback("merchant-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });

  byId("consent-offer").addEventListener("change",()=>{
    const offer=consentOffers.find(x=>x.offer_id===byId("consent-offer").value);
    byId("consent-merchant-id").value=offer?.merchant_id || "";
    byId("consent-id").value=offer ? "mesa-consent-"+crypto.randomUUID() : "";
    byId("consent-scope").textContent=offer ? offer.amount+" "+offer.currency+" · Valid until "+new Date(offer.expires_at).toLocaleString() : "No offer selected.";
    byId("authorize-account").disabled=!offer || !assignedRoles().includes("merchant_owner");
  });
  byId("payment-consent-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const merchantId = byId("consent-merchant-id").value.trim();
    const offer=consentOffers.find(x=>x.offer_id===byId("consent-offer").value);
    if(!offer || Date.parse(offer.expires_at)<=Date.now() || offer.merchant_id!==merchantId){feedback("merchant-feedback","Open a current confirmed offer before authorizing the receiving account.","is-error");return;}
    const payload = {
      operation_id:consentOperationId,offer_id:offer.offer_id,amount:offer.amount,currency:offer.currency,expires_at:offer.expires_at,
      consent_id: byId("consent-id").value.trim(),
      bank_account_id: byId("bank-account-id").value.trim(),
      declared_legal_name: byId("declared-legal-name").value.trim()
    };
    if (!merchantId || !payload.consent_id || !payload.bank_account_id || !payload.declared_legal_name) {
      feedback("merchant-feedback", "Complete all payment-account consent fields.", "is-error");
      return;
    }
    const button = byId("authorize-account"); button.disabled = true;
    try {
      const result = await requestJson("/merchants/" + encodeURIComponent(merchantId) + "/payment-account-consents", { method: "POST", body: JSON.stringify(payload) });
      feedback("merchant-feedback", "Payment-account consent recorded · " + result.consent_id + ". Pey account preflight and subsequent QR checks remain mandatory.", "is-success");
    } catch (error) { feedback("merchant-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });

  byId("payment-qr-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const operationId = byId("qr-operation-id").value.trim();
    const payload = {
      authorization_id: byId("qr-authorization-id").value.trim(),
      merchant_account_consent_id: byId("qr-consent-id").value.trim(),
      concept: byId("qr-concept").value.trim(),
      num_ref: byId("qr-reference").value.trim()
    };
    if (!operationId || Object.values(payload).some((value) => !value)) {
      feedback("merchant-feedback", "Complete the operation, buyer authorization, account consent, concept and reference.", "is-error");
      return;
    }
    const button = byId("create-payment-qr"); button.disabled = true;
    try {
      const result = await requestJson("/operations/" + encodeURIComponent(operationId) + "/payment-qr", { method: "POST", body: JSON.stringify(payload) });
      feedback("merchant-feedback", "CoDi payment request returned from Pey. Awaiting independent payment confirmation.", "is-success");
      showView("passport");
      await loadPassport(operationId);
    } catch (error) { feedback("merchant-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });

  async function loadPassport(operationId) {
    feedback("passport-feedback", "Requesting the participant-authorized record…", "");
    byId("passport-result").hidden = true;
    try {
      const data = await requestJson("/operations/" + encodeURIComponent(operationId) + "/passport", { method: "GET" });
      renderPassport(data);
      feedback("passport-feedback", "Passport retrieved from the MESA API. Fields not supplied by the record remain unfilled.", "is-success");
    } catch (error) {
      feedback("passport-feedback", error.message, "is-error");
    }
  }

  byId("evidence-upload-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const operationId = byId("operation-id").value.trim();
    const file = byId("evidence-file").files[0];
    if (!operationId || !file) {
      feedback("evidence-feedback", "Open an operation passport and select an evidence file.", "is-error");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      feedback("evidence-feedback", "Evidence uploads are limited to 5 MB per file from this interface.", "is-error");
      return;
    }
    const button = byId("upload-evidence"); button.disabled = true;
    try {
      const encoded = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
        reader.onerror = () => reject(new Error("The selected file could not be read."));
        reader.readAsDataURL(file);
      });
      const result = await requestJson("/operations/" + encodeURIComponent(operationId) + "/evidence", {
        method: "POST",
        body: JSON.stringify({
          content_base64: encoded, media_type: file.type || "application/octet-stream",
          file_name: file.name, source_reference: byId("evidence-source").value.trim()
        })
      });
      feedback("evidence-feedback", "Evidence durably uploaded · " + result.evidence_id + " · SHA-256 " + result.sha256, "is-success");
      await loadPassport(operationId);
    } catch (error) { feedback("evidence-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });

  byId("publish-public-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const operationId = byId("operation-id").value.trim();
    if (!operationId || !byId("public-consent").checked) { feedback("public-publish-feedback", "Open a passport and explicitly authorize publication.", "is-error"); return; }
    const button = byId("publish-public-button"); button.disabled = true;
    try {
      const result = await requestJson("/operations/" + encodeURIComponent(operationId) + "/public-evidence", { method: "POST", body: JSON.stringify({ authorized: true, scope: byId("public-scope").value.trim() }) });
      feedback("public-publish-feedback", "Public receipt published · " + result.reference + ". Share only this reference.", "is-success");
    } catch (error) { feedback("public-publish-feedback", error.message, "is-error"); }
    finally { button.disabled = false; }
  });
  byId("passport-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const id = byId("operation-id").value.trim();
    if (!id || byId("load-passport").disabled) return;
    await loadPassport(id);
  });

  byId("check-health").addEventListener("click", async () => {
    if (!apiBase()) {
      setConnection("error", "API not configured", "Add the deployed API URL in web/config.js");
      toast("MESA API address is not configured.");
      return;
    }
    try {
      const response = await fetch(apiBase() + "/health", { headers: { "Accept": "application/json" } });
      const data = await response.json();
      if (!response.ok || data.status !== "alive") throw new Error("API liveness not confirmed (HTTP " + response.status + ")");
      setConnection("connected", "API reachable", "Payments: check your verified receiving account.");
      setReadiness("API reachable", "For personal CoDi, open Request Money and verify your receiving account. Commercial payments require the exact offer and participant authorizations.");
      toast("API responded. Verify payment availability in your private workspace.");
    } catch (error) {
      setConnection("error", "API connection failed", error.message);
      toast(error.message);
    }
  });

  async function refreshEnvironmentStatus() {
    if (!apiBase()) {
      byId("settings-api-title").textContent = "Environment configuration missing";
      byId("settings-api-copy").textContent = "The published environment has no API Gateway URL. Configure the public GitHub Actions variables after an authorized AWS deployment.";
      return;
    }
    try {
      const response = await fetch(apiBase() + "/health", { headers: { "Accept": "application/json" } });
      const data = await response.json();
      if (!response.ok) throw new Error("Health check returned HTTP " + response.status);
      byId("settings-api-title").textContent = "API reachable";
      byId("settings-api-copy").textContent = "Payment availability depends on the verified receiving account and operation. No global payment status is asserted.";
      setConnection("connected", "API reachable", "Payments: check your verified receiving account.");
    } catch (error) {
      byId("settings-api-title").textContent = "API connection failed";
      byId("settings-api-copy").textContent = error.message;
      setConnection("error", "API connection failed", error.message);
    }
  }

  function personalStateLabel(status) {
    return ({CREATION_RESERVED:"Creation reserved — check provider before repeating",
      CREATION_OUTCOME_UNKNOWN:"Creation uncertain — operator review required",
      QR_CREATED:"Request created — payment not yet observed",
      PAYMENT_OBSERVED:"Payment observed by provider read-back",
      REVIEW_REQUIRED:"Payment discrepancy or multiple payments — review required"})[status] || humanLabel(status);
  }
  function personalRecordCard(record, showQR) {
    const card=element("article","need-card");
    card.append(element("div","eyebrow",record.record_type==="LINKED_ACCOUNT_TEST"?"LINKED ACCOUNT TEST":"PERSONAL COLLECTION"),element("h3","",record.concept || "CoDi request"),
      element("strong","",record.amount+" "+record.currency),element("p","need-meta",personalStateLabel(record.status)),
      element("p","need-meta","Created: "+(record.created_at ? new Date(record.created_at).toLocaleString() : "Not reported")));
    if(record.expires_at)card.append(element("p","need-meta","QR validity: "+new Date(record.expires_at).toLocaleString()));
    if(showQR && record.qr_string && Date.parse(record.expires_at)>Date.now())renderCodiInstrument(card,record,Date.parse(record.expires_at));
    if(record.qr_id){
      const reconcile=element("button","button button-secondary","Check received payments");reconcile.type="button";
      reconcile.addEventListener("click",async()=>{
        reconcile.disabled=true;
        try{await reconcilePersonalRequest(record.request_id);await loadPersonal();}
        catch(e){feedback("personal-feedback",e.message,"is-error");card.append(element("p","need-meta",e.message));}
        finally{reconcile.disabled=false;}
      });card.append(reconcile);
    }
    const receipts=record.receipts || [];
    if(receipts.length){
      const section=element("section","mesa-history");section.append(element("h4","","Received payments"));
      for(const receipt of receipts){section.append(element("p","",receipt.amount+" "+receipt.currency+" · "+new Date(receipt.date_paid*1000).toLocaleString()),element("p","need-meta","Pey transaction "+receipt.transaction_id+" · Direct provider read-back"));}
      section.append(element("p","need-meta",record.evidence_notice));card.append(section);
    }
    const safe={...record};delete safe.qr_string;delete safe.qr_image_base64;
    const controls=element("div","mesa-export-actions");
    const json=element("button","button button-secondary","Export record · JSON");json.type="button";
    json.addEventListener("click",()=>downloadPrivateFile("mesa-personal-"+record.request_id+".json",JSON.stringify(safe,null,2),"application/json"));
    const html=element("button","button button-secondary","Export readable record");html.type="button";
    html.addEventListener("click",()=>{
      const doc=document.implementation.createHTMLDocument("MESA · Personal CoDi record");
      const style=doc.createElement("style");style.textContent="body{font:16px/1.6 system-ui;color:#1b222c;max-width:760px;margin:48px auto;padding:24px}h1{font-size:36px}p{overflow-wrap:anywhere}";
      doc.head.append(style);doc.body.append(element("h1","",record.record_type==="LINKED_ACCOUNT_TEST"?"MESA · Linked account test":"MESA · Personal collection"),element("h2","",record.amount+" "+record.currency),
        element("p","","Concept: "+record.concept),element("p","","Status: "+personalStateLabel(record.status)),
        element("p","","Created: "+record.created_at),element("p","","Provider returned: "+(record.provider_returned_at || "Not reported")),
        element("p","","Last checked: "+(record.last_checked_at || "Not checked")));
      for(const receipt of receipts)doc.body.append(element("p","",receipt.amount+" "+receipt.currency+" · "+new Date(receipt.date_paid*1000).toISOString()+" · "+receipt.transaction_id));
      doc.body.append(element("p","",record.evidence_notice),element("p","","Private record; not a CEP or signed-webhook verification."));
      downloadPrivateFile("mesa-personal-"+record.request_id+".html","<!doctype html>"+doc.documentElement.outerHTML,"text/html");
    });controls.append(html,json);card.append(controls);
    const raw=element("details","passport-json");raw.append(element("summary","","Machine-readable record"),element("pre","",JSON.stringify(safe,null,2)));card.append(raw);
    return card;
  }
  function updatePersonalCreation(){
    byId("personal-create").disabled=!personalVerified || personalBlocked || personalLoading;
  }
  async function loadPersonal(){
    if(!session)return;
    const status=byId("personal-account-status");
    try{
      const data=await requestJson("/personal-payments");
      const approved=data.account_status==="CONNECTION_RECORDED";
      const linked=data.connection_mode==="LINKED_ACCOUNT_TEST";
      byId("personal-amount").readOnly=linked;
      if(linked)byId("personal-amount").value="0.01";
      const rows=data.requests || [];
      personalRows=rows;
      const unknown=rows.some(r=>["CREATION_RESERVED","CREATION_OUTCOME_UNKNOWN"].includes(r.status));
      personalBlocked=unknown || data.coverage==="PARTIAL";
      if(!approved)personalVerified=false;
      status.textContent=approved&&linked?(personalVerified?"Pey key access confirmed; recipient ownership unverified. One-cent test only.":"Linked-account test connected. Verify key access."):approved?(personalVerified?"Receiving account verified during this session.":"Account connected. Verify its activation directly with Pey."):"Connect or register your own receiving account. No MESA approval queue.";
      byId("profile-personal-status").textContent=status.textContent;
      byId("personal-onboarding").hidden=approved;
      if(!approved && data.registration){
        byId("personal-connect-mode").value="link";personalConnectionMode();
        byId("personal-connect-mode").querySelector('option[value="register"]').disabled=true;
        if(data.registration.bank_account_id)byId("personal-bank-id").value=data.registration.bank_account_id;
        status.textContent="Previous registration recorded. Connect its returned ID, or check Pey before trying again. Do not register a duplicate.";
      }
      byId("personal-verify").disabled=!approved;
      byId("personal-create-form").hidden=!approved;
      updatePersonalCreation();
      for(const [id,showQR] of [["personal-requests",true],["personal-activity",false]]){
        const target=byId(id);target.replaceChildren();
        if(!rows.length)target.append(element("p","need-meta","No personal requests recorded."));
        for(const row of rows)target.append(personalRecordCard(row,showQR));
        if(data.coverage==="PARTIAL")target.append(element("p","need-meta","History is partial. Review with operator before creating another request."));
      }
      if(unknown)feedback("personal-feedback","A previous QR creation has an uncertain outcome. Check it with the operator before creating a replacement.","is-error");
    }catch(e){personalRows=[];personalVerified=false;personalBlocked=true;updatePersonalCreation();status.textContent=e.message;byId("profile-personal-status").textContent=e.message;}
  }
  async function reconcilePersonalRequest(id) {
    if(personalReconciling.has(id))return null;
    personalReconciling.add(id);
    try{return await requestJson("/personal-payments/reconcile",{method:"POST",body:JSON.stringify({request_id:id})});}
    finally{personalReconciling.delete(id);}
  }
  async function automaticPersonalReadback(){
    const visible=()=>["money","activity","observatory"].some(v=>byId("view-"+v)&&!byId("view-"+v).hidden);
    if(!session||document.hidden||!visible()||personalAutoBusy||personalLoading||personalReconciling.size||Date.now()<personalAutoNext)return;
    personalAutoBusy=true;
    try{
      await loadPersonal();
      const rows=personalRows.filter(r=>r.status==="QR_CREATED"&&r.qr_id&&Date.parse(r.created_at)>Date.now()-7200000)
        .sort((a,b)=>(Date.parse(a.last_checked_at)||0)-(Date.parse(b.last_checked_at)||0)).slice(0,2);
      for(const row of rows){
        if(!session||document.hidden||!visible())break;
        const result=await reconcilePersonalRequest(row.request_id);
        if(result?.request?.status==="PAYMENT_OBSERVED")feedback("personal-feedback","Payment observed by Pey. Receipt saved.","is-success");
      }
      if(rows.length)await loadPersonal();
      if(byId("view-observatory")&&!byId("view-observatory").hidden)await loadObservatory();
      personalAutoNext=Date.now()+60000;
    }catch(e){personalAutoNext=Date.now()+120000;feedback("personal-feedback","Automatic payment check incomplete: "+e.message,"is-error");}
    finally{personalAutoBusy=false;}
  }
  window.setInterval(automaticPersonalReadback,60000);
  function personalConnectionMode() {
    const register=byId("personal-connect-mode").value==="register";
    const linked=byId("personal-connect-mode").value==="linked-test";
    byId("personal-id-wrap").hidden=register||linked;
    byId("personal-bank-id").disabled=register||linked;
    byId("personal-bank-id").required=!register&&!linked;
    byId("personal-clabe-wrap").hidden=!register;
    byId("personal-clabe").disabled=!register;
    byId("personal-clabe").required=register;
    byId("personal-connect-button").textContent=register?"Register my account with Pey":linked?"Connect linked account for test":"Connect my account";
  }
  byId("personal-connect-mode").addEventListener("change",personalConnectionMode);
  personalConnectionMode();
  byId("personal-connect-form").addEventListener("submit",async event=>{
    const form=event.currentTarget;
    event.preventDefault();if(!byId("personal-connect-confirm").checked)return;
    const button=byId("personal-connect-button");button.disabled=true;
    const register=byId("personal-connect-mode").value==="register";
    const payload={api_key:byId("personal-key").value.trim(),account_holder_name:byId("personal-holder").value.trim(),confirmed:true};
    if(byId("personal-connect-mode").value==="linked-test")payload.linked_account_test=true;
    else if(register)payload.clabe=byId("personal-clabe").value.trim();
    else payload.bank_account_id=byId("personal-bank-id").value.trim();
    try{
      const data=await requestJson("/personal-payments/connect-account",{method:"POST",body:JSON.stringify(payload)});
      form.reset();personalConnectionMode();
      feedback("personal-feedback","Account recorded · Pey status: "+humanLabel(data.provider_status)+". Verify receiving account before collecting.","is-success");
      await loadPersonal();
    }catch(e){feedback("personal-feedback",e.message,"is-error");await loadPersonal();}
    finally{byId("personal-key").value="";byId("personal-clabe").value="";button.disabled=false;}
  });
  byId("personal-verify").addEventListener("click",async()=>{
    personalVerified=false;updatePersonalCreation();
    const button=byId("personal-verify");button.disabled=true;
    try{
      const data=await requestJson("/personal-payments/verify-account",{method:"POST",body:"{}"});
      personalVerified=data.account_status==="ACTIVE"||data.account_status==="KEY_ACCESS_CONFIRMED";
      feedback("personal-feedback",data.account_status==="KEY_ACCESS_CONFIRMED"?"Pey key access confirmed. One-cent test only; recipient ownership unverified.":personalVerified?"Pey confirmed active receiving account: "+data.account_holder_name:"Account not ready. Provider status: "+humanLabel(data.provider_status)+(data.ownership_scope_matches===false?" · Account holder or entity does not match.":""),personalVerified?"is-success":"is-error");
      await loadPersonal();
      if(!personalVerified){const detail="Receiving account not ready · Pey: "+humanLabel(data.provider_status)+(data.ownership_scope_matches===false?" · Account holder or entity does not match.":"");byId("personal-account-status").textContent=detail;byId("profile-personal-status").textContent=detail;}
    }catch(e){feedback("personal-feedback",e.message,"is-error");}
    finally{button.disabled=false;updatePersonalCreation();}
  });
  byId("personal-create-form").addEventListener("submit",async event=>{
    const form=event.currentTarget;
    event.preventDefault();if(!personalVerified || personalBlocked || personalLoading || !byId("personal-confirm").checked)return;
    personalLoading=true;updatePersonalCreation();
    if(!personalReference)personalReference=crypto.randomUUID();
    try{
      const data=await requestJson("/personal-payments",{method:"POST",body:JSON.stringify({request_id:personalReference,
        amount:byId("personal-amount").value.trim(),concept:byId("personal-concept").value.trim(),confirmed:true})});
      if(data.request?.status==="QR_CREATED"){form.reset();personalReference=null;}
      feedback("personal-feedback",personalStateLabel(data.request?.status),"");
      await loadPersonal();
    }catch(e){feedback("personal-feedback",e.message,"is-error");await loadPersonal();}
    finally{personalLoading=false;updatePersonalCreation();}
  });
  byId("personal-refresh").addEventListener("click",loadPersonal);

  async function loadProfile() {
    if(!session)return;
    try {
      const data=await requestJson("/profile");
      const p=data.profile || {};
      for(const [id,key] of [["profile-given","given_name"],["profile-family","family_name"],["profile-display","display_name"],["profile-birth","birth_date"]])byId(id).value=p[key] || "";
      byId("profile-age").textContent=data.age ?? "Not provided";
      byId("profile-email").textContent=data.email || "Not reported";
      byId("profile-roles").textContent=(data.roles || []).map(humanLabel).join(" · ");
      feedback("profile-feedback",data.profile_status==="SELF_DECLARED"?"Profile saved privately.":"You can add optional profile information.","");
    } catch(error){feedback("profile-feedback",error.message,"is-error");}
  }
  byId("profile-form").addEventListener("submit",async event=>{
    event.preventDefault();const button=byId("profile-save");button.disabled=true;
    try {
      await requestJson("/profile",{method:"PUT",body:JSON.stringify({given_name:byId("profile-given").value,family_name:byId("profile-family").value,display_name:byId("profile-display").value,birth_date:byId("profile-birth").value})});
      await loadProfile();
    }catch(error){feedback("profile-feedback",error.message,"is-error");}finally{button.disabled=false;}
  });
  byId("reset-password").addEventListener("click",()=>{
    if(window.confirm("Sign out to recover your password through the secure Cognito sign-in screen? Choose Forgot your password there."))signOut();
  });
  function openOperation(id) {byId("operation-id").value=id;showView("passport");return loadPassport(id);}
  function operationButton(id,label="Open passport") {
    const button=element("button","button button-secondary",label);button.type="button";
    button.addEventListener("click",()=>openOperation(id));return button;
  }
  function renderParticipantActivity() {
    const activity=byId("activity-results"), pay=byId("pay-operations");activity.replaceChildren();pay.replaceChildren();
    const filter=byId("activity-filter").value;
    for(const need of ownedNeeds) {
      if(filter==="all" || (filter==="open"&&need.need_status==="OPEN") || (filter==="completed"&&need.need_status==="COMPLETED")){
        const card=element("article","need-card");card.append(element("h3","",need.description),element("p","need-meta",humanLabel(need.need_status)+" · Search "+humanLabel(need.search_status)),element("p","need-meta",String(need.quantity)+" "+need.unit+" · "+(need.currency || "")));
        if(need.operation_id)card.append(operationButton(need.operation_id,"View evidence & receipts"));activity.append(card);
      }
      if(need.operation_id && need.need_status==="OPEN"){
        const card=element("article","need-card");card.append(element("h3","",need.description),element("p","need-meta","Payment availability must be checked in the operation."),operationButton(need.operation_id,"Review payment"));pay.append(card);
      }
    }
    if(!activity.childNodes.length)activity.append(element("p","need-meta","No requests returned for this filter."));
    if(!pay.childNodes.length)pay.append(element("p","need-meta","No open linked requests returned."));
  }
  byId("activity-filter").addEventListener("change",renderParticipantActivity);
  byId("activity-refresh").addEventListener("click",()=>{refreshNeeds();loadPersonal();});
  function renderAgentChoices(){
    const select=byId("agents-need"), previous=select.value;select.replaceChildren();
    for(const need of ownedNeeds){const option=element("option","",need.description);option.value=need.need_id;select.append(option);}
    if(ownedNeeds.some(n=>n.need_id===previous))select.value=previous;
    if(!ownedNeeds.length){byId("agents-results").replaceChildren();byId("agents-status").textContent="No owned requests returned.";}
  }
  async function loadAgents(){
    const id=byId("agents-need").value,root=byId("agents-results"),status=byId("agents-status");
    root.replaceChildren();if(!id){status.textContent="Choose a request.";return;}
    status.textContent="Loading recorded decisions…";
    try {
      const history=await requestJson("/needs/"+encodeURIComponent(id)+"/passport");
      const linked=history.linked_operation || {};
      const runs=[...(history.agent_runs || []),...(linked.agent_runs || [])];
      const executions=[...(history.agent_executions || []),...(linked.agent_executions || [])];
      const handoffs=[...(history.agent_handoffs || []),...(linked.agent_handoffs || [])];
      const groups=new Map();
      for(const execution of executions){const key=execution.agent_id || "Unreported agent";if(!groups.has(key))groups.set(key,[]);groups.get(key).push(execution);}
      for(const [agent,items] of groups){
        const card=element("details","agent-passport-card");card.append(element("summary","",humanLabel(agent)+" · "+items.length+" recorded action(s)"));
        for(const execution of items){
          const run=runs.find(x=>x.run_id===execution.run_id) || {};
          const body=element("article","agent-execution");
          let output={};try{output=JSON.parse(execution.output_json || "{}");}catch{}
          body.append(element("h4","",humanLabel(execution.status)),element("p","need-meta",execution.executed_at || "Time not reported"),
            element("p","","Responsibility: "+(execution.agent_responsibility || "Not reported")),
            element("p","","Recorded decision: "+(typeof output.summary==="string"?output.summary:"No decision summary recorded.")),
            element("p","","Initiated by: "+humanLabel(run.initiated_by_role)+" · "+(run.initiated_by_id || "Identity not reported")),
            element("p","need-meta","Initiation does not authorize payment. Human authorization is shown in the operation passport."));
          for(const reason of handoffs.filter(h=>h.run_id===execution.run_id && h.from_agent===agent))body.append(element("p","","Handoff reason: "+(reason.reason || "Not reported")));
          for(const field of ["findings","blockers"]){if(Array.isArray(output[field]))for(const item of output[field])if(typeof item==="string")body.append(element("p","need-meta",humanLabel(field)+": "+item));}
          if(history.need?.linked_operation_id)body.append(operationButton(history.need.linked_operation_id,"Read operation passport"));
          const raw=element("details","passport-json");raw.append(element("summary","","Machine-readable action"),element("pre","",JSON.stringify({execution,run},null,2)));body.append(raw);card.append(body);
        }
        root.append(card);
      }
      const discovery=[...(history.events || []),...(linked.events || [])].filter(e=>e.event_type==="SUPPLIER_DISCOVERY_RETURNED");
      if(discovery.length){const card=element("details","agent-passport-card");card.append(element("summary","","Catalog discovery · "+discovery.length+" recorded action(s)"));for(const e of discovery){card.append(element("p","",String((e.payload?.candidates || []).length)+" observed variants · "+(e.occurred_at || "Time not reported")));}if(history.need?.linked_operation_id)card.append(operationButton(history.need.linked_operation_id));root.append(card);}
      status.textContent=groups.size||discovery.length?"Recorded actions only. Missing reasons remain unreported.":"No agent executions or catalog discovery recorded for this request.";
    }catch(error){status.textContent=error.message;}
  }
  byId("agents-need").addEventListener("change",loadAgents);
  byId("agents-refresh").addEventListener("click",loadAgents);
  async function loadSales(){
    const root=byId("sales-results"),status=byId("sales-status");root.replaceChildren();status.textContent="Loading merchant offer history…";
    try{
      const result=await requestJson("/merchant-sales");for(const sale of result.offers || []){
        const card=element("article","need-card");card.append(element("h3","",sale.description || "Merchant offer"),element("strong","",sale.amount+" "+sale.currency),element("p","need-meta","Offer: "+humanLabel(sale.offer_status)+" · Payment: "+humanLabel(sale.payment_status)+" · Delivery: "+humanLabel(sale.fulfillment_status)));if(sale.operation_id)card.append(operationButton(sale.operation_id));root.append(card);
      }
      status.textContent=(result.offers || []).length+" offers returned. "+(result.coverage==="PARTIAL"?"History is partial; older records may be omitted.":"Bounded history scan completed.")+" An offer is not proof of payment.";
    }catch(error){status.textContent=error.message;}
  }
  byId("sales-refresh").addEventListener("click",loadSales);

  async function loadObservatory() {
    const status = byId("observatory-status");
    const output = byId("observatory-result");
    if (!apiBase() || !session) { status.textContent = "Sign in and configure the MESA API to inspect persisted metrics."; output.textContent = ""; return; }
    status.textContent = "Loading persisted event metrics…";
    try {
      const result = await requestJson("/observatory", { method: "GET" });
      output.replaceChildren();
      const grid=element("div","mesa-metrics-grid");
      for (const [key,metric] of Object.entries(result.metrics || {})) {
        const card=element("article","mesa-metric");
        card.append(element("div","eyebrow",humanLabel(key)),element("strong","mesa-metric-value",metric.evidence_status==="NOT_OBSERVED" ? "—" : String(metric.value ?? "—")),element("p","need-meta",humanLabel(metric.evidence_status)),element("p","need-meta",metric.definition || ""),element("small","need-meta","Denominator: "+String(metric.denominator ?? "—")));
        grid.append(card);
      }
      output.append(grid); const tech=element("details","passport-json");tech.append(element("summary","","Technical metrics"),element("pre","",JSON.stringify(result,null,2)));output.append(tech);
      status.textContent = result.operation_count ? "Metrics returned from persisted event records." : "No persisted operation events were observed for this period.";
    } catch (error) { status.textContent = error.message; output.textContent = ""; }
  }

  byId("refresh-observatory").addEventListener("click", loadObservatory);
  async function initialize() {
    try {
      await completeSignInCallback();
    } catch (error) {
      feedback("request-feedback", error.message, "is-error");
    }
    showView(viewFromLocation(), { syncUrl: false });
    await refreshEnvironmentStatus();
    updateActionAvailability();
    if (session && apiBase()) {
      await refreshNeeds();
      if (assignedRoles().includes("merchant_owner")) await refreshConnections();
    }
  }
  initialize();
})();