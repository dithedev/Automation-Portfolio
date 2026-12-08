const STORAGE_KEY = "kb_rag_session_v1";

// Cold-start / fetch-failure fallback only. Canonical copy: /static/locales/en.json
const DEFAULTS = {
  brand_mark: "FlowDesk",
  skip_link: "Skip to question",
  app_title: "Knowledge Base Assistant",
  chat_aria_label: "Conversation",
  privacy_notice:
    "Questions, retrieved evidence, and bounded conversation memory may be sent to the model provider. Session tokens stay in this browser tab only. Non-English answers are best effort.",
  question_label: "Question",
  question_placeholder: "Ask about plans, billing, integrations, or limits…",
  submit: "Send",
  cancel: "Cancel",
  retry: "Retry",
  new_session: "New chat",
  delete_session: "Delete",
  claims_label: "Claims",
  sources_label: "Sources",
  unanswered_label: "Unanswered parts",
  clarification_label: "Clarification needed",
  source_drawer_title: "Source document",
  loading: "Working on your question…",
  best_effort: "Best effort language",
  error_generic: "Something went wrong. You can retry.",
  error_conflict: "This chat is busy or out of date. Refresh history and try again.",
  empty_answer: "No answer yet.",
  session_created: "Chat session ready.",
  session_deleted: "Chat session deleted.",
  session_active: "Chat session active.",
  role_user: "You",
  role_assistant: "Assistant",
  details_label: "Details",
  close: "Close",
};

const state = {
  locale: { ...DEFAULTS },
  sessionId: null,
  token: null,
  revision: 0,
  lastPayload: null,
  lastClientTurnId: null,
  controller: null,
  inFlight: false,
  sources: {},
  lastFailed: false,
};

function t(key, fallback = "") {
  return state.locale[key] || DEFAULTS[key] || fallback || key;
}

function el(id) {
  return document.getElementById(id);
}

function setText(id, value) {
  const node = el(id);
  if (node) node.textContent = value;
}

function clearChildren(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function setAskDisabled(disabled) {
  const submit = el("submit");
  if (submit) submit.disabled = disabled;
  const question = el("question");
  if (question) question.disabled = disabled;
}

function loadSession() {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    state.sessionId = parsed.sessionId || null;
    state.token = parsed.token || null;
    state.revision = parsed.revision || 0;
  } catch {
    sessionStorage.removeItem(STORAGE_KEY);
  }
}

function saveSession() {
  if (!state.sessionId || !state.token) {
    sessionStorage.removeItem(STORAGE_KEY);
    return;
  }
  sessionStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({
      sessionId: state.sessionId,
      token: state.token,
      revision: state.revision,
    }),
  );
}

async function loadLocale() {
  try {
    const res = await fetch("/static/locales/en.json");
    if (!res.ok) return;
    const data = await res.json();
    state.locale = { ...DEFAULTS, ...data };
    applyLabels();
  } catch {
    // Keep DEFAULTS / HTML labels; UI must work without the fetch.
  }
}

function applyLabels() {
  document.title = t("app_title");
  setText("brand-mark", t("brand_mark"));
  setText("skip-link", t("skip_link"));
  setText("app-title", t("app_title"));
  setText("privacy", t("privacy_notice"));
  setText("new-session", t("new_session"));
  setText("delete-session", t("delete_session"));
  setText("question-label", t("question_label"));
  const question = el("question");
  if (question) question.placeholder = t("question_placeholder");
  setText("submit", t("submit"));
  setText("cancel", t("cancel"));
  setText("retry", t("retry"));
  setText("drawer-title", t("source_drawer_title"));
  setText("drawer-close", t("close"));
  const chat = el("chat-main");
  if (chat) chat.setAttribute("aria-label", t("chat_aria_label"));
}

function headers(extra = {}) {
  const h = { "Content-Type": "application/json", ...extra };
  if (state.token) h["X-Session-Token"] = state.token;
  h["X-Client-Id"] = "web-ui";
  return h;
}

function roleLabel(role) {
  if (role === "user") return t("role_user");
  if (role === "assistant") return t("role_assistant");
  return role;
}

function appendTurn(role, text, options = {}) {
  const list = el("history-list");
  const item = document.createElement("li");
  item.className = `turn turn-${role}`;
  const who = document.createElement("span");
  who.className = "turn-role";
  who.textContent = roleLabel(role);
  const body = document.createElement("p");
  body.className = "turn-body";
  body.textContent = text;
  item.appendChild(who);
  item.appendChild(body);
  if (options.status) {
    const meta = document.createElement("div");
    meta.className = "meta-row";
    const chip = document.createElement("span");
    chip.className = "status-chip";
    chip.dataset.status = options.status;
    chip.textContent = options.statusLabel || options.status;
    meta.appendChild(chip);
    if (options.bestEffort) {
      const effort = document.createElement("span");
      effort.className = "status-chip";
      effort.textContent = t("best_effort");
      meta.appendChild(effort);
    }
    item.appendChild(meta);
  }
  if (options.clarification) {
    const banner = document.createElement("div");
    banner.className = "banner";
    banner.textContent = `${t("clarification_label")}: ${options.clarification}`;
    item.appendChild(banner);
  }
  if (options.citations?.length) {
    const cites = document.createElement("div");
    cites.className = "cite-row";
    for (const source of options.citations) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cite";
      button.textContent = source.source_id;
      button.addEventListener("click", () => openSource(source.source_id));
      cites.appendChild(button);
    }
    item.appendChild(cites);
  }
  if (options.details) {
    const details = document.createElement("details");
    details.className = "detail-block";
    const summary = document.createElement("summary");
    summary.textContent = t("details_label");
    details.appendChild(summary);
    details.appendChild(options.details);
    item.appendChild(details);
  }
  list.appendChild(item);
  item.scrollIntoView({ block: "end", behavior: "smooth" });
  return item;
}

function showWorking(visible) {
  const live = el("live-turn");
  const cancel = el("cancel");
  clearChildren(live);
  if (!visible) {
    live.classList.add("hidden");
    cancel.hidden = true;
    return;
  }
  live.classList.remove("hidden");
  cancel.hidden = false;
  const wrap = document.createElement("div");
  wrap.className = "turn turn-assistant";
  const who = document.createElement("span");
  who.className = "turn-role";
  who.textContent = roleLabel("assistant");
  const working = document.createElement("div");
  working.className = "working";
  const dots = document.createElement("span");
  dots.className = "working-dots";
  dots.setAttribute("aria-hidden", "true");
  for (let index = 0; index < 3; index += 1) {
    dots.appendChild(document.createElement("span"));
  }
  const label = document.createElement("span");
  label.textContent = t("loading");
  working.appendChild(dots);
  working.appendChild(label);
  wrap.appendChild(who);
  wrap.appendChild(working);
  live.appendChild(wrap);
  live.scrollIntoView({ block: "end", behavior: "smooth" });
}

function buildDetails(data) {
  const fragment = document.createDocumentFragment();
  if ((data.claims || []).length) {
    const heading = document.createElement("strong");
    heading.textContent = t("claims_label");
    fragment.appendChild(heading);
    const list = document.createElement("ul");
    for (const claim of data.claims || []) {
      const item = document.createElement("li");
      item.textContent = claim.text;
      list.appendChild(item);
    }
    fragment.appendChild(list);
  }
  if ((data.unanswered_parts || []).length) {
    const heading = document.createElement("strong");
    heading.textContent = t("unanswered_label");
    fragment.appendChild(heading);
    const list = document.createElement("ul");
    for (const part of data.unanswered_parts || []) {
      const item = document.createElement("li");
      item.textContent = part;
      list.appendChild(item);
    }
    fragment.appendChild(list);
  }
  if ((data.sources || []).length) {
    const heading = document.createElement("strong");
    heading.textContent = t("sources_label");
    fragment.appendChild(heading);
    const list = document.createElement("ul");
    for (const source of data.sources || []) {
      const item = document.createElement("li");
      item.textContent = `${source.source_id} · ${source.document_id}`;
      list.appendChild(item);
    }
    fragment.appendChild(list);
  }
  return fragment.childNodes.length ? fragment : null;
}

function renderAssistantAnswer(data) {
  state.sources = {};
  for (const source of data.sources || []) {
    state.sources[source.source_id] = source;
  }
  const bestEffort =
    data.language_support_level === "best_effort" ||
    (data.answer_language && data.answer_language !== "en");
  appendTurn("assistant", data.answer || t("empty_answer"), {
    status: data.status || "answered",
    statusLabel: `${data.status || "answered"}${data.grounded ? " · grounded" : ""}`,
    bestEffort,
    clarification: data.clarification_question || "",
    citations: data.sources || [],
    details: buildDetails(data),
  });
  if (data.session) {
    state.revision = data.session.revision;
    saveSession();
  }
}

async function createSession() {
  const res = await fetch("/v1/sessions", {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("session_create_failed");
  const data = await res.json();
  state.sessionId = data.session_id;
  state.token = data.token;
  state.revision = data.revision;
  saveSession();
  setText("session-status", t("session_created"));
  clearChildren(el("history-list"));
  showWorking(false);
  el("error-text").textContent = "";
  el("retry").hidden = true;
}

async function ensureSession() {
  if (state.sessionId && state.token) return;
  await createSession();
  setText("session-status", t("session_active"));
}

async function deleteSession() {
  if (!state.sessionId || !state.token) {
    clearChildren(el("history-list"));
    showWorking(false);
    setText("session-status", t("session_deleted"));
    return;
  }
  await fetch(`/v1/sessions/${state.sessionId}`, {
    method: "DELETE",
    headers: headers(),
  });
  state.sessionId = null;
  state.token = null;
  state.revision = 0;
  saveSession();
  clearChildren(el("history-list"));
  showWorking(false);
  el("error-text").textContent = "";
  el("retry").hidden = true;
  setText("session-status", t("session_deleted"));
}

async function refreshHistory() {
  const list = el("history-list");
  clearChildren(list);
  if (!state.sessionId || !state.token) return;
  const res = await fetch(`/v1/sessions/${state.sessionId}/messages`, {
    headers: headers(),
  });
  if (!res.ok) return;
  const data = await res.json();
  state.revision = data.revision;
  saveSession();
  for (const message of data.messages || []) {
    appendTurn(message.role, message.content);
  }
}

function allowlistedUrl(url) {
  try {
    const parsed = new URL(url, window.location.origin);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

async function openSource(sourceId) {
  const source = state.sources[sourceId];
  if (!source || !allowlistedUrl(source.url)) return;
  const drawer = el("source-drawer");
  const content = el("drawer-content");
  content.textContent = t("loading");
  drawer.showModal();
  const res = await fetch(source.url, { headers: headers() });
  if (!res.ok) {
    content.textContent = t("error_generic");
    return;
  }
  const data = await res.json();
  content.textContent = data.content || "";
}

function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return `turn-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function resizeQuestion() {
  const question = el("question");
  question.style.height = "auto";
  question.style.height = `${Math.min(question.scrollHeight, 144)}px`;
}

async function submitAsk({ retry = false } = {}) {
  if (state.inFlight) return;
  const question = el("question").value.trim();
  if (!question && !retry) return;
  const text = retry && state.lastPayload ? state.lastPayload.question : question;
  if (!text) return;

  state.inFlight = true;
  state.lastFailed = false;
  setAskDisabled(true);
  el("error-text").textContent = "";
  el("retry").hidden = true;
  state.controller = new AbortController();

  try {
    await ensureSession();
  } catch {
    el("error-text").textContent = t("error_generic");
    state.inFlight = false;
    setAskDisabled(false);
    state.controller = null;
    state.lastFailed = true;
    el("retry").hidden = false;
    return;
  }

  if (!retry) {
    appendTurn("user", text);
    el("question").value = "";
    resizeQuestion();
  }
  showWorking(true);

  const clientTurnId = retry && state.lastClientTurnId ? state.lastClientTurnId : uuid();
  state.lastClientTurnId = clientTurnId;
  const payload = {
    question: text,
    answer_language: "auto",
    session_id: state.sessionId,
    client_turn_id: clientTurnId,
    expected_revision: state.revision,
  };
  state.lastPayload = payload;

  try {
    const res = await fetch("/v1/ask", {
      method: "POST",
      headers: headers(),
      body: JSON.stringify(payload),
      signal: state.controller.signal,
    });
    const data = await res.json();
    showWorking(false);
    if (!res.ok) {
      const code = data?.error?.code || "";
      el("error-text").textContent =
        code === "REVISION_CONFLICT" ? t("error_conflict") : data?.error?.message || t("error_generic");
      appendTurn("assistant", t("error_generic"), { status: "error" });
      state.lastFailed = true;
      el("retry").hidden = false;
      return;
    }
    renderAssistantAnswer(data);
  } catch (error) {
    showWorking(false);
    if (error.name !== "AbortError") {
      el("error-text").textContent = t("error_generic");
      appendTurn("assistant", t("error_generic"), { status: "error" });
      state.lastFailed = true;
      el("retry").hidden = false;
    }
  } finally {
    state.inFlight = false;
    setAskDisabled(false);
    state.controller = null;
  }
}

function wireEvents() {
  el("ask-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submitAsk();
  });
  el("question").addEventListener("input", resizeQuestion);
  el("question").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitAsk();
    }
  });
  el("cancel").addEventListener("click", () => {
    if (state.controller) state.controller.abort();
    showWorking(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.controller) {
      state.controller.abort();
      showWorking(false);
    }
  });
  el("retry").addEventListener("click", () => submitAsk({ retry: true }));
  el("new-session").addEventListener("click", () =>
    createSession().catch(() => {
      el("error-text").textContent = t("error_generic");
    }),
  );
  el("delete-session").addEventListener("click", () =>
    deleteSession().catch(() => {
      el("error-text").textContent = t("error_generic");
    }),
  );
}

async function boot() {
  loadSession();
  wireEvents();
  applyLabels();
  resizeQuestion();
  void loadLocale();
  if (state.sessionId && state.token) {
    setText("session-status", t("session_active"));
    await refreshHistory();
  }
}

boot();
