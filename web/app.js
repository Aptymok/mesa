(() => {
  "use strict";

  const config = window.MESA_CONFIG || {};
  let session = window.MESA_SESSION || null;
  let idToken = null;
  const byId = (id) => document.getElementById(id);
  const views = ["overview", "requests", "merchant", "passport"];
  let healthState = "unknown";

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

  function updateActionAvailability() {
    const ready = Boolean(apiBase() && session && typeof session.getIdToken === "function");
    byId("submit-request").disabled = !ready;
    byId("load-passport").disabled = !ready;
    byId("refresh-needs").disabled = !ready;
    byId("sign-in").hidden = Boolean(session);
    byId("sign-in").disabled = !authConfigReady();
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

  function showView(name) {
    if (!views.includes(name)) return;
    views.forEach((view) => {
      const section = byId("view-" + view);
      const active = view === name;
      section.hidden = !active;
      section.classList.toggle("is-visible", active);
    });
    document.querySelectorAll("[data-view]").forEach((button) => {
      button.classList.toggle("is-active", button.dataset.view === name);
    });
    const labels = { overview: "Overview", requests: "Requests", merchant: "Merchant workspace", passport: "Operation passport" };
    byId("breadcrumb-current").textContent = labels[name];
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
    if (!apiBase()) throw new Error("The MESA API address has not been configured.");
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
      throw new Error(message + " (HTTP " + response.status + ")");
    }
    return payload;
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function renderPassport(data) {
    const root = byId("passport-result");
    root.replaceChildren();
    root.hidden = false;
    const title = element("h2", "", "Operation passport");
    root.append(title);
    const id = data.operation_id || data.operationId || byId("operation-id").value.trim();
    root.append(element("div", "passport-meta", "OPERATION · " + id));

    const grid = element("div", "passport-grid");
    const values = [
      ["OPERATION STATUS", data.operation_status || data.status || "Not supplied"],
      ["PAYMENT STATUS", data.payment_status || "Not supplied"],
      ["FULFILLMENT STATUS", data.fulfillment_status || "Not supplied"],
      ["EPISTEMIC STATUS", data.epistemic_status || "Not supplied"],
      ["EVENT COUNT", Array.isArray(data.events) ? data.events.length : "Not supplied"],
      ["CHAIN VALIDATION", data.chain_valid === true ? "Valid" : data.chain_valid === false ? "Contradicted" : "Not supplied"]
    ];
    values.forEach(([label, value]) => {
      const cell = element("div", "passport-cell");
      cell.append(element("small", "", label), element("strong", "", value));
      grid.append(cell);
    });
    root.append(grid);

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
      maximum_unit_price: String(form.get("maximum_unit_price") || "").trim() || undefined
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
      event.currentTarget.reset();
      await refreshNeeds();
      showView("overview");
    } catch (error) {
      feedback("request-feedback", error.message, "is-error");
    } finally {
      button.textContent = "Create need →";
      updateActionAvailability();
    }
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
      if (!response.ok) throw new Error("Health check returned HTTP " + response.status);
      setConnection("connected", "API reachable", "Readiness: " + (data.readiness || "not reported"));
      setReadiness("API reachable · readiness " + (data.readiness || "unknown"), "A reachable API does not mean payment processing or production operations are enabled.");
      toast("MESA API responded. Production readiness: " + (data.readiness || "unknown"));
    } catch (error) {
      setConnection("error", "API connection failed", error.message);
      toast(error.message);
    }
  });

  setConnection("unknown", "Connection not configured", "Waiting for a deployed API");
  updateActionAvailability();
})();