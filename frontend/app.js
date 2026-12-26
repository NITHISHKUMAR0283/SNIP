const API_BASE = "http://127.0.0.1:8000";
const accessTokenKey = "snip_access_token";

let accessToken = localStorage.getItem(accessTokenKey);
let passwordChangeToken = null;
let passwordResetToken = null;
let passwordSetupToken = null;
let passwordResetMode = "link";
let passwordResetEmail = "";
let currentEmail = localStorage.getItem("snip_user_email") || "";
let users = [];
let roles = [];
let currentTenantId = null;
let isAdmin = false;
let workspaceContext = null;
let workspaces = [];
let workspaceRoles = [];
let selectedWorkspaceId = null;
let selectedWorkspaceRole = null;
let currentWorkspaceLinks = [];
let sharedLinks = [];
let trashedLinks = [];
let workspaceReports = [];
let activeDialogLinkId = null;
let appView = "overview";

const byId = (id) => document.getElementById(id);
const authLayout = byId("auth-layout");
const appLayout = byId("app-layout");
byId("google-login-button").href = `${API_BASE}/login/google`;

window.addEventListener("storage", (event) => {
  if (event.storageArea === localStorage && event.key === accessTokenKey) {
    window.location.reload();
  }
});

document.querySelectorAll("[data-current-year]").forEach((element) => {
  element.textContent = new Date().getFullYear();
});

function showAuthView(name) {
  document.querySelectorAll(".auth-view").forEach((view) => {
    view.hidden = view.id !== `${name}-view`;
  });

  document.querySelectorAll(".auth-tab").forEach((tab) => {
    const active = tab.dataset.show === name;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  });

  const activeStep = name === "signup" ? "workspace" : "access";
  document.querySelectorAll(".step-item").forEach((step) => {
    step.classList.toggle("active", step.dataset.step === activeStep);
  });
}

document.querySelectorAll("[data-show]").forEach((button) => {
  button.addEventListener("click", () => showAuthView(button.dataset.show));
});

function setMessage(element, message, kind = "error") {
  element.textContent = message;
  element.classList.toggle("success", kind === "success");
  element.classList.toggle("info", kind === "info");
}

function clearMessage(element) {
  element.textContent = "";
  element.classList.remove("success");
  element.classList.remove("info");
}

function detailFromResponse(payload, fallback) {
  if (typeof payload?.detail === "string") return payload.detail;
  if (Array.isArray(payload?.detail)) {
    return payload.detail.map((item) => item.msg).filter(Boolean).join(" ");
  }
  if (typeof payload?.detail?.message === "string") {
    return payload.detail.message;
  }
  return fallback;
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.token) headers.set("Authorization", `Bearer ${options.token}`);
  if (options.body && !(options.body instanceof URLSearchParams)) {
    headers.set("Content-Type", "application/json");
  }

  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers,
    });
  } catch {
    const error = new Error("Cannot reach the API. Start the backend and try again.");
    error.status = 0;
    throw error;
  }

  if (response.status === 204) return null;

  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(
      detailFromResponse(payload, `Request failed (${response.status}).`),
    );
    error.status = response.status;
    if (response.status === 401 && accessToken && !appLayout.hidden) {
      signOut();
      setMessage(
        byId("login-message"),
        "Your session expired or your account is no longer active. Please sign in again.",
      );
    }
    if (Number.isInteger(payload?.detail?.attempts_remaining)) {
      error.attemptsRemaining = payload.detail.attempts_remaining;
    }
    throw error;
  }
  return payload;
}

function setBusy(form, busy, buttonText = "Please wait…") {
  const button = form.querySelector('button[type="submit"]');
  if (!button) return;
  button.disabled = busy;
  if (busy) {
    button.dataset.originalText = button.querySelector("span")?.textContent || button.textContent;
    const label = button.querySelector("span");
    if (label) label.textContent = buttonText;
  } else {
    const label = button.querySelector("span");
    if (label && button.dataset.originalText) label.textContent = button.dataset.originalText;
    delete button.dataset.originalText;
  }
}

function formValues(form) {
  return Object.fromEntries(new FormData(form).entries());
}

byId("signup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("signup-message");
  clearMessage(message);
  setBusy(form, true, "Creating workspace…");

  const values = formValues(form);
  const payload = {
    tenant_name: values.tenant_name.trim(),
    email_domain: values.email_domain.trim().replace(/^@/, "").toLowerCase(),
    user_name: values.user_name.trim(),
    email: values.email.trim(),
    password: values.password,
  };

  try {
    await api("/auth/signup", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    byId("login-email").value = payload.email;
    byId("login-password").value = "";
    setMessage(
      message,
      "Workspace created. Sign in with your admin email and password.",
      "success",
    );
    setTimeout(() => showAuthView("login"), 1200);
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

byId("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("login-message");
  clearMessage(message);
  setBusy(form, true, "Signing in…");

  const values = formValues(form);
  const submittedEmail = values.email.trim();
  try {
    const response = await api("/login", {
      method: "POST",
      body: new URLSearchParams({
        username: submittedEmail,
        password: values.password,
      }),
    });

    currentEmail = submittedEmail;
    localStorage.setItem("snip_user_email", currentEmail);
    if (response.requires_password_change) {
      passwordChangeToken = response.password_change_token;
      byId("new-password").value = "";
      byId("confirm-password").value = "";
      showAuthView("password-change");
      return;
    }

    accessToken = response.access_token;
    localStorage.setItem(accessTokenKey, accessToken);
    await showDashboard();
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

byId("password-change-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("password-change-message");
  clearMessage(message);

  const values = formValues(form);
  if (values.new_password !== values.confirm_password) {
    setMessage(message, "The passwords do not match.");
    return;
  }
  if (!passwordChangeToken) {
    setMessage(message, "Your password-change session expired. Sign in again.");
    showAuthView("login");
    return;
  }

  setBusy(form, true, "Saving password…");
  try {
    const response = await api("/login/change-password", {
      method: "POST",
      token: passwordChangeToken,
      body: JSON.stringify({ new_password: values.new_password }),
    });
    passwordChangeToken = null;
    accessToken = response.access_token;
    localStorage.setItem(accessTokenKey, accessToken);
    localStorage.setItem("snip_user_email", currentEmail);
    await showDashboard();
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

byId("reset-request-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("reset-request-message");
  clearMessage(message);
  const values = formValues(form);
  const isOtp = values.delivery_method === "otp";
  setBusy(form, true, isOtp ? "Sending code…" : "Sending link…");

  const email = values.email.trim();
  try {
    const response = await api("/login/password-reset/request", {
      method: "POST",
      body: JSON.stringify({
        email,
        delivery_method: values.delivery_method,
      }),
    });
    setMessage(message, response.detail, "info");
    if (isOtp) {
      passwordResetMode = "otp";
      passwordResetEmail = email;
      passwordResetToken = null;
      passwordSetupToken = null;
      byId("reset-otp-email").value = email;
      byId("reset-otp-code").value = "";
      byId("reset-otp-code").required = true;
      byId("reset-otp-fields").hidden = false;
      const attemptsRemaining = response.attempts_remaining;
      const attemptsMessage = byId("reset-otp-attempts");
      attemptsMessage.hidden = !Number.isInteger(attemptsRemaining);
      attemptsMessage.textContent = Number.isInteger(attemptsRemaining)
        ? `${attemptsRemaining} incorrect attempts remaining.`
        : "";
      byId("reset-confirm-title").textContent = "Enter your reset code";
      byId("reset-link-eyebrow").textContent = "CHECK YOUR EMAIL";
      byId("reset-submit-label").textContent = "Reset password";
      setMessage(
        byId("reset-link-message"),
        "If an eligible account exists, a six-digit code may be sent. It expires in 10 minutes.",
        "info",
      );
      showAuthView("reset-confirm");
    }
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

function updateResetMethodHint() {
  const isOtp = byId("reset-delivery-method").value === "otp";
  byId("reset-request-submit-label").textContent = isOtp
    ? "Send reset code"
    : "Send reset link";
  byId("reset-method-hint").textContent = isOtp
    ? "Enter the six-digit code from your email to choose a new password."
    : "Open the link from your email to choose a new password.";
}

byId("reset-delivery-method").addEventListener("change", updateResetMethodHint);

byId("reset-confirm-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("reset-confirm-message");
  clearMessage(message);

  const values = formValues(form);
  if (values.new_password !== values.confirm_password) {
    setMessage(message, "The passwords do not match.");
    return;
  }
  const isSetupLink = Boolean(passwordSetupToken);
  const isOtpReset = passwordResetMode === "otp" && !passwordResetToken && !passwordSetupToken;
  if (!isOtpReset && !passwordResetToken && !passwordSetupToken) {
    setMessage(message, "This link or code is missing or expired. Request a new one.");
    return;
  }
  const token = passwordSetupToken || passwordResetToken;
  const endpoint = isSetupLink
    ? "/login/setup-password/confirm"
    : isOtpReset
      ? "/login/password-reset/confirm-otp"
      : "/login/password-reset/confirm";
  if (isOtpReset && !/^\d{6}$/.test(values.code.trim())) {
    setMessage(message, "Enter the six-digit code from your email.");
    return;
  }
  setBusy(form, true, isSetupLink ? "Setting password…" : "Resetting password…");
  try {
    const response = await api(endpoint, {
      method: "POST",
      body: JSON.stringify(
        isOtpReset
          ? {
              email: values.email,
              code: values.code.trim(),
              new_password: values.new_password,
            }
          : {
              token,
              new_password: values.new_password,
            },
      ),
    });
    passwordResetToken = null;
    passwordSetupToken = null;
    passwordResetMode = "link";
    if (isOtpReset) byId("login-email").value = passwordResetEmail;
    passwordResetEmail = "";
    form.reset();
    setMessage(message, response.detail, "success");
    setTimeout(() => showAuthView("login"), 1200);
  } catch (error) {
    if (isOtpReset && Number.isInteger(error.attemptsRemaining)) {
      const attemptsRemaining = error.attemptsRemaining;
      const attemptsMessage = byId("reset-otp-attempts");
      attemptsMessage.hidden = false;
      attemptsMessage.textContent = attemptsRemaining > 0
        ? `${attemptsRemaining} incorrect attempts remaining.`
        : "No attempts remain. Request a new reset code.";
    } else if (isOtpReset && error.message === "The reset code is invalid or expired") {
      byId("reset-otp-attempts").hidden = true;
    }
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

function displayNameFromEmail(email) {
  const name = (email || "Workspace user").split("@")[0].replace(/[._-]+/g, " ");
  return name.replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function setProfile(name, email, role) {
  const safeName = name || displayNameFromEmail(email);
  byId("profile-name").textContent = safeName;
  const selectedWorkspace = workspaces.find(
    (workspace) => workspace.workspace_id === selectedWorkspaceId,
  );
  byId("workspace-name").textContent = selectedWorkspace?.name || "Your workspace";
  byId("workspace-email").textContent = email || "";
  byId("profile-role").textContent = role;
  byId("profile-avatar").textContent = (safeName[0] || "S").toUpperCase();
  byId("workspace-avatar").textContent = (safeName[0] || "S").toUpperCase();
  byId("dashboard-greeting").textContent = `Good to have you back, ${safeName.split(" ")[0]}.`;
}

function showAppShell() {
  authLayout.hidden = true;
  appLayout.hidden = false;
}

function showAuthShell() {
  appLayout.hidden = true;
  authLayout.hidden = false;
  showAuthView("login");
}

async function showDashboard() {
  showAppShell();
  const message = byId("dashboard-message");
  message.textContent = "Loading your workspace…";
  message.className = "dashboard-message";

  try {
    workspaceContext = await api("/workspaces/context", { token: accessToken });
    currentTenantId = workspaceContext.tenant_id;
    currentEmail = workspaceContext.email;
    localStorage.setItem("snip_user_email", currentEmail);
    workspaces = workspaceContext.workspaces;
    isAdmin = workspaceContext.company_role.toLowerCase() === "admin";
    if (isAdmin) {
      [users, roles] = await Promise.all([
        api("/users", { token: accessToken }),
        api("/roles", { token: accessToken }),
      ]);
      renderRoles();
      renderUsers();
    } else {
      users = [];
      roles = [];
    }

    byId("people-nav").hidden = !isAdmin;
    byId("admin-dashboard").hidden = !isAdmin;
    byId("member-dashboard").hidden = isAdmin;
    selectedWorkspaceId = workspaces.some(
      (workspace) => workspace.workspace_id === selectedWorkspaceId,
    )
      ? selectedWorkspaceId
      : workspaces[0]?.workspace_id || null;
    renderWorkspacePicker();
    setProfile(
      workspaceContext.user_name,
      workspaceContext.email,
      selectedWorkspace()?.role || workspaceContext.company_role,
    );
    if (selectedWorkspaceId) await loadWorkspaceData();
    await loadSharedLinks();
    showAppView("overview");
    message.textContent = "";
  } catch (error) {
    if (error.status === 401) {
      return;
    }
    message.classList.add("error");
    message.textContent = error.message;
    byId("admin-dashboard").hidden = true;
    byId("member-dashboard").hidden = true;
  }
}

function selectedWorkspace() {
  return workspaces.find(
    (workspace) => workspace.workspace_id === selectedWorkspaceId,
  ) || null;
}

function renderWorkspacePicker() {
  const picker = byId("workspace-picker");
  picker.replaceChildren();
  workspaces.forEach((workspace) => {
    picker.add(new Option(`${workspace.name} · ${workspace.role}`, String(workspace.workspace_id)));
  });
  picker.value = selectedWorkspaceId ? String(selectedWorkspaceId) : "";
  picker.disabled = workspaces.length < 2;
}

function showAppView(name) {
  if (name === "trash" && selectedWorkspaceRole === "viewer") name = "links";
  appView = name;
  const viewIds = {
    overview: isAdmin ? ["admin-dashboard"] : ["member-dashboard"],
    people: isAdmin ? ["admin-dashboard"] : [],
    workspaces: ["workspace-view"],
    links: ["links-view"],
    analytics: ["analytics-view"],
    reports: ["reports-view"],
    shared: ["shared-view"],
    trash: ["trash-view"],
  };
  for (const id of [
    "admin-dashboard",
    "member-dashboard",
    "workspace-view",
    "links-view",
    "analytics-view",
    "reports-view",
    "shared-view",
    "trash-view",
  ]) {
    byId(id).hidden = !(viewIds[name] || []).includes(id);
  }
  document.querySelectorAll(".side-nav [data-app-view], #people-nav").forEach((item) => {
    item.classList.toggle(
      "active",
      (item.dataset.appView || "people") === name,
    );
  });
  byId("breadcrumb-current").textContent = {
    overview: "Overview",
    people: "People",
    workspaces: "Workspaces",
    links: "Links",
    analytics: "Analytics",
    reports: "Reports",
    shared: "Shared with me",
    trash: "Trash",
  }[name] || "Overview";
  if (name === "links" && selectedWorkspaceId) loadWorkspaceData();
  if (name === "analytics" && selectedWorkspaceId) loadAnalytics();
  if (name === "reports" && selectedWorkspaceId) loadReports();
  if (name === "trash" && selectedWorkspaceId) loadTrash();
  if (name === "shared") loadSharedLinks();
}

async function navigateToAppView(name) {
  if (!accessToken) return;
  try {
    await api("/workspaces/context", { token: accessToken });
  } catch {
    // api() clears the session and returns to login when the account is disabled.
    return;
  }
  if (accessToken) showAppView(name);
}

document.querySelectorAll(".side-nav [data-app-view]").forEach((button) => {
  button.addEventListener("click", () => navigateToAppView(button.dataset.appView));
});
byId("people-nav").addEventListener("click", () => {
  if (isAdmin) navigateToAppView("people");
});
byId("workspace-picker").addEventListener("change", async (event) => {
  selectedWorkspaceId = Number(event.currentTarget.value);
  const workspace = selectedWorkspace();
  setProfile(
    workspaceContext.user_name,
    workspaceContext.email,
    workspace?.role || workspaceContext.company_role,
  );
  await loadWorkspaceData();
  if (appView === "trash") {
    if (selectedWorkspaceRole === "viewer") showAppView("links");
    else await loadTrash();
  }
  if (appView === "analytics") {
    await loadAnalytics();
  }
  if (appView === "reports") {
    await loadReports();
  }
});

function renderWorkspaceCards() {
  const list = byId("workspace-list");
  list.replaceChildren();
  workspaces.forEach((workspace) => {
    const card = document.createElement("article");
    card.className = "workspace-card";
    const title = document.createElement("h3");
    title.textContent = workspace.name;
    const description = document.createElement("p");
    description.textContent = workspace.description || "No description provided.";
    const role = document.createElement("span");
    role.className = "role-label";
    role.textContent = workspace.role;
    const count = document.createElement("span");
    count.className = "role-label";
    count.textContent = `${workspace.member_count} people`;
    const open = document.createElement("button");
    open.type = "button";
    open.className = "row-action";
    open.dataset.workspaceId = String(workspace.workspace_id);
    open.textContent = "Open workspace";
    card.append(title, description, role, count, open);
    list.append(card);
  });
}

async function loadSelectableUsers(workspaceId = null) {
  const path = workspaceId
    ? `/workspaces/${workspaceId}/available-users`
    : "/workspaces/selectable-users";
  return api(path, { token: accessToken });
}

function fillUserSelect(select, people, placeholder) {
  select.replaceChildren();
  if (placeholder) select.add(new Option(placeholder, ""));
  people.forEach((person) => {
    select.add(
      new Option(`${person.user_name} · ${person.email}`, String(person.user_id)),
    );
  });
}

function fillWorkspaceRoleSelect(select, selectedRole = "", placeholder = "") {
  select.replaceChildren();
  if (placeholder) select.add(new Option(placeholder, ""));
  workspaceRoles.forEach((role) => {
    select.add(new Option(`${role[0].toUpperCase()}${role.slice(1)}`, role));
  });
  select.value = selectedRole;
  select.disabled = workspaceRoles.length === 0;
}

async function loadWorkspaceData() {
  const workspace = selectedWorkspace();
  if (!workspace) {
    workspaceRoles = [];
    fillWorkspaceRoleSelect(
      byId("new-member-workspace-role"),
      "",
      "Choose a workspace role",
    );
    byId("workspace-members-panel").hidden = true;
    byId("links-title").textContent = "Links";
    document.querySelector('[data-app-view="reports"]').hidden = false;
    currentWorkspaceLinks = [];
    renderLinks();
    return;
  }
  selectedWorkspaceRole = workspace.role;
  byId("workspace-members-title").textContent = `People in ${workspace.name}`;
  byId("links-title").textContent = `Links in ${workspace.name}`;
  byId("export-links").hidden = workspace.role === "viewer";
  byId("create-link-form").hidden = workspace.role === "viewer";
  document.querySelector('[data-app-view="trash"]').hidden = workspace.role === "viewer";
  document.querySelector('[data-app-view="analytics"]').hidden = false;
  document.querySelector('[data-app-view="reports"]').hidden = false;
  byId("show-edit-workspace").hidden = workspace.role !== "coordinator";
  byId("workspace-members-panel").hidden = false;
  byId("add-workspace-member-form").hidden = workspace.role !== "coordinator";

  const isCoordinator = workspace.role === "coordinator";
  const [members, links, availableRoles, availableUsers] = await Promise.all([
    api(`/workspaces/${workspace.workspace_id}/members`, { token: accessToken }),
    api(`/workspaces/${workspace.workspace_id}/links`, { token: accessToken }),
    isCoordinator
      ? api("/workspaces/roles", { token: accessToken })
      : Promise.resolve([]),
    isCoordinator
      ? loadSelectableUsers(workspace.workspace_id)
      : Promise.resolve([]),
  ]);
  workspaceRoles = availableRoles;
  fillWorkspaceRoleSelect(
    byId("new-member-workspace-role"),
    "",
    "Choose a workspace role",
  );
  currentWorkspaceLinks = links;
  renderWorkspaceMembers(members);
  renderLinks();
  if (isCoordinator) {
    fillUserSelect(
      byId("available-workspace-user"),
      availableUsers,
      availableUsers.length ? "Choose an account" : "No active accounts to add",
    );
  }
  renderWorkspaceCards();
}

async function loadAnalytics() {
  const workspace = selectedWorkspace();
  if (!workspace) return;
  const days = Number(byId("analytics-period").value);
  const message = byId("analytics-message");
  message.textContent = "";
  byId("analytics-title").textContent = `Link analytics · ${workspace.name}`;
  byId("analytics-scope").textContent = "Clicks over time for the selected workspace.";
  byId("analytics-period-caption").textContent = `In the last ${days} days`;
  try {
    const data = await api(
      `/workspaces/${workspace.workspace_id}/analytics?days=${days}`,
      { token: accessToken },
    );
    byId("analytics-scope").textContent =
      "Analytics for all active links in this workspace.";
    byId("analytics-total-clicks").textContent = String(data.total_clicks);

    const chart = byId("analytics-chart");
    chart.replaceChildren();
    const maxClicks = Math.max(1, ...data.clicks_by_day.map((item) => item.clicks));
    data.clicks_by_day.forEach((item, index) => {
      const bar = document.createElement("div");
      bar.className = "analytics-bar";
      bar.title = `${item.date}: ${item.clicks} ${item.clicks === 1 ? "click" : "clicks"}`;
      bar.setAttribute("aria-label", bar.title);
      const fill = document.createElement("span");
      fill.style.height = `${Math.max(item.clicks ? 4 : 0, (item.clicks / maxClicks) * 100)}%`;
      const label = document.createElement("small");
      label.textContent = index === 0 || index === data.clicks_by_day.length - 1
        || index % Math.ceil(data.clicks_by_day.length / 6) === 0
        ? new Date(`${item.date}T00:00:00`).toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
        })
        : "";
      bar.append(fill, label);
      chart.append(bar);
    });

    const rows = byId("analytics-link-rows");
    rows.replaceChildren();
    data.top_links.forEach((item) => {
      const row = document.createElement("tr");
      const title = document.createElement("td");
      title.textContent = item.title || "Untitled link";
      const alias = document.createElement("td");
      alias.textContent = `/${item.alias}`;
      const clicks = document.createElement("td");
      clicks.textContent = String(item.clicks);
      row.append(title, alias, clicks);
      rows.append(row);
    });
    byId("analytics-empty").hidden = data.total_clicks > 0;
  } catch (error) {
    setMessage(message, error.message);
  }
}

byId("analytics-period").addEventListener("change", loadAnalytics);

function reportStorageKey() {
  return `snip_reports_${encodeURIComponent((currentEmail || "unknown").toLowerCase())}`;
}

function readStoredReports() {
  try {
    const saved = JSON.parse(localStorage.getItem(reportStorageKey()) || "[]");
    return Array.isArray(saved) ? saved : [];
  } catch {
    return [];
  }
}

function saveStoredReports() {
  localStorage.setItem(reportStorageKey(), JSON.stringify(workspaceReports));
}

function formatReportDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Unknown" : date.toLocaleString();
}

function renderReports() {
  const body = byId("report-rows");
  body.replaceChildren();
  const reports = workspaceReports.filter(
    (report) => report.workspace_id === selectedWorkspaceId,
  );
  byId("reports-empty").hidden = reports.length > 0;
  reports.forEach((report) => {
    const row = document.createElement("tr");
    const requested = document.createElement("td");
    requested.textContent = formatReportDate(report.created_at);
    const state = document.createElement("td");
    const expired = new Date(report.expires_at).getTime() <= Date.now();
    state.textContent = expired ? "Expired" : report.status;
    const expiry = document.createElement("td");
    expiry.textContent = formatReportDate(report.expires_at);
    const actions = document.createElement("td");
    if (expired) {
      actions.textContent = "Generate a new report";
    } else if (report.status === "ready") {
      const download = document.createElement("button");
      download.type = "button";
      download.className = "row-action";
      download.dataset.reportAction = "download";
      download.dataset.reportId = report.report_id;
      download.textContent = "Download CSV";
      actions.append(download);
    } else if (report.status === "failed") {
      actions.textContent = "No download available";
    } else {
      const refresh = document.createElement("button");
      refresh.type = "button";
      refresh.className = "row-action";
      refresh.dataset.reportAction = "refresh";
      refresh.dataset.reportId = report.report_id;
      refresh.textContent = "Check status";
      actions.append(refresh);
    }
    row.append(requested, state, expiry, actions);
    body.append(row);
  });
}

async function loadReports() {
  const isViewer = selectedWorkspaceRole === "viewer";
  byId("reports-access-note").hidden = !isViewer;
  byId("create-report-form").hidden = isViewer;
  byId("report-rows").closest(".table-scroll").hidden = isViewer;
  byId("reports-empty").hidden = isViewer;
  workspaceReports = isViewer ? [] : readStoredReports();
  byId("reports-title").textContent = `Reports · ${selectedWorkspace()?.name || "Workspace"}`;
  if (!isViewer) renderReports();
}

byId("create-report-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!selectedWorkspaceId || selectedWorkspaceRole === "viewer") return;
  const form = event.currentTarget;
  const message = byId("report-message");
  clearMessage(message);
  setBusy(form, true, "Requesting report…");
  try {
    const report = await api("/reports", {
      method: "POST",
      token: accessToken,
      body: JSON.stringify({
        workspace_id: selectedWorkspaceId,
        days: Number(byId("report-days").value),
        expiry_value: Number(byId("report-expiry-value").value),
        expiry_unit: byId("report-expiry-unit").value,
        simulate_worker_failure: byId("report-simulate-failure").checked,
      }),
    });
    workspaceReports = [
      { ...report, workspace_id: selectedWorkspaceId },
      ...readStoredReports().filter((item) => item.report_id !== report.report_id),
    ];
    saveStoredReports();
    renderReports();
    setMessage(
      message,
      report.status === "queued" && byId("report-simulate-failure").checked
        ? "Failure drill queued. The worker will retry, then mark it failed and dead-letter the final message."
        : "Report requested. Use Check status until it is ready to download.",
      "success",
    );
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

function updateReportExpiryLimit() {
  const value = byId("report-expiry-value");
  const unit = byId("report-expiry-unit").value;
  value.max = unit === "days" ? "7" : "604800";
  value.step = "1";
}

byId("report-expiry-unit").addEventListener("change", updateReportExpiryLimit);
updateReportExpiryLimit();

byId("report-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-report-action]");
  if (!button) return;
  const report = workspaceReports.find((item) => item.report_id === button.dataset.reportId);
  if (!report || report.workspace_id !== selectedWorkspaceId) return;
  const message = byId("report-message");
  clearMessage(message);
  button.disabled = true;
  try {
    if (button.dataset.reportAction === "refresh") {
      const current = await api(`/reports/${encodeURIComponent(report.report_id)}`, {
        token: accessToken,
      });
      Object.assign(report, current);
      saveStoredReports();
      renderReports();
      setMessage(message, `Report status: ${current.status}.`, "info");
      return;
    }
    const response = await fetch(`${API_BASE}/reports/${encodeURIComponent(report.report_id)}/download`, {
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      throw new Error(detailFromResponse(payload, `Download failed (${response.status}).`));
    }
    const result = await response.json();
    const link = document.createElement("a");
    link.href = result.download_url;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Download CSV";
    link.title = `Download link expires ${formatReportDate(result.expires_at)}`;
    button.replaceWith(link);
    report.expires_at = result.expires_at;
    saveStoredReports();
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    if (button.isConnected) button.disabled = false;
  }
});

function renderWorkspaceMembers(members) {
  const body = byId("workspace-member-rows");
  body.replaceChildren();
  members.forEach((member) => {
    const row = document.createElement("tr");
    const person = document.createElement("td");
    const name = document.createElement("strong");
    name.textContent = member.user_name;
    const email = document.createElement("small");
    email.textContent = member.email;
    person.append(name, document.createElement("br"), email);
    const companyRole = document.createElement("td");
    companyRole.textContent = member.company_role;
    const workspaceRole = document.createElement("td");
    if (selectedWorkspaceRole === "coordinator") {
      const select = document.createElement("select");
      select.dataset.memberRole = String(member.user_id);
      fillWorkspaceRoleSelect(select, member.workspace_role);
      workspaceRole.append(select);
    } else {
      workspaceRole.textContent = member.workspace_role;
    }
    const status = document.createElement("td");
    status.textContent = member.status;
    const actions = document.createElement("td");
    if (
      selectedWorkspaceRole === "coordinator"
      && member.user_id !== workspaceContext.user_id
    ) {
      const save = document.createElement("button");
      save.type = "button";
      save.className = "row-action";
      save.dataset.memberAction = "update";
      save.dataset.userId = String(member.user_id);
      save.textContent = "Save role";
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "row-action danger";
      remove.dataset.memberAction = "remove";
      remove.dataset.userId = String(member.user_id);
      remove.textContent = "Remove";
      actions.append(save, remove);
    }
    row.append(person, companyRole, workspaceRole, status, actions);
    body.append(row);
  });
}

byId("workspace-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-workspace-id]");
  if (!button) return;
  selectedWorkspaceId = Number(button.dataset.workspaceId);
  renderWorkspacePicker();
  await loadWorkspaceData();
  showAppView("links");
});

byId("show-create-workspace").addEventListener("click", async () => {
  const form = byId("create-workspace-form");
  form.hidden = !form.hidden;
  if (form.hidden) return;
  try {
    const people = await loadSelectableUsers();
    fillUserSelect(byId("new-workspace-members"), people);
    fillUserSelect(byId("new-workspace-viewers"), people);
  } catch (error) {
    setMessage(byId("workspace-create-message"), error.message);
  }
});
byId("cancel-create-workspace").addEventListener("click", () => {
  byId("create-workspace-form").hidden = true;
  byId("create-workspace-form").reset();
});

byId("show-edit-workspace").addEventListener("click", () => {
  const workspace = selectedWorkspace();
  if (!workspace) return;
  const form = byId("edit-workspace-form");
  byId("edit-workspace-name").value = workspace.name;
  byId("edit-workspace-description").value = workspace.description || "";
  byId("workspace-edit-message").textContent = "";
  form.hidden = !form.hidden;
});

byId("cancel-edit-workspace").addEventListener("click", () => {
  byId("edit-workspace-form").hidden = true;
  byId("edit-workspace-form").reset();
});

byId("edit-workspace-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("workspace-edit-message");
  const values = formValues(form);
  setBusy(form, true, "Saving changes…");
  try {
    await api(`/workspaces/${selectedWorkspaceId}`, {
      method: "PATCH",
      token: accessToken,
      body: JSON.stringify({
        name: values.name.trim(),
        description: values.description.trim(),
      }),
    });
    form.hidden = true;
    await refreshWorkspaceContext();
    setMessage(message, "Workspace details updated.", "success");
    showDashboardMessage("Workspace details updated.");
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

byId("create-workspace-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = byId("workspace-create-message");
  clearMessage(message);
  setBusy(form, true, "Creating workspace…");
  const memberIds = Array.from(byId("new-workspace-members").selectedOptions)
    .map((option) => Number(option.value));
  const viewerIds = Array.from(byId("new-workspace-viewers").selectedOptions)
    .map((option) => Number(option.value));
  try {
    const workspace = await api("/workspaces", {
      method: "POST",
      token: accessToken,
      body: JSON.stringify({
        name: byId("new-workspace-name").value.trim(),
        description: byId("new-workspace-description").value.trim(),
        member_ids: Array.from(new Set([...memberIds, ...viewerIds])),
        viewer_ids: viewerIds,
      }),
    });
    form.reset();
    form.hidden = true;
    await refreshWorkspaceContext(workspace.workspace_id);
    setMessage(message, "Workspace created.", "success");
    showAppView("workspaces");
  } catch (error) {
    setMessage(message, error.message);
  } finally {
    setBusy(form, false);
  }
});

async function refreshWorkspaceContext(preferredWorkspaceId = selectedWorkspaceId) {
  workspaceContext = await api("/workspaces/context", { token: accessToken });
  workspaces = workspaceContext.workspaces;
  selectedWorkspaceId = workspaces.some(
    (workspace) => workspace.workspace_id === preferredWorkspaceId,
  )
    ? preferredWorkspaceId
    : workspaces[0]?.workspace_id || null;
  renderWorkspacePicker();
  renderWorkspaceCards();
  setProfile(
    workspaceContext.user_name,
    workspaceContext.email,
    selectedWorkspace()?.role || workspaceContext.company_role,
  );
  await loadWorkspaceData();
}

byId("add-workspace-member-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const values = formValues(event.currentTarget);
  try {
    await api(`/workspaces/${selectedWorkspaceId}/members`, {
      method: "POST",
      token: accessToken,
      body: JSON.stringify({
        user_id: Number(values.user_id),
        role: values.role,
      }),
    });
    event.currentTarget.reset();
    await refreshWorkspaceContext();
    showDashboardMessage("Person added to the workspace.");
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
});

byId("workspace-member-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-member-action]");
  if (!button) return;
  const userId = Number(button.dataset.userId);
  try {
    if (button.dataset.memberAction === "remove") {
      if (!window.confirm("Remove this person from the workspace?")) return;
      await api(`/workspaces/${selectedWorkspaceId}/members/${userId}`, {
        method: "DELETE",
        token: accessToken,
      });
    } else {
      const role = byId("workspace-member-rows")
        .querySelector(`[data-member-role="${userId}"]`).value;
      await api(`/workspaces/${selectedWorkspaceId}/members/${userId}`, {
        method: "PATCH",
        token: accessToken,
        body: JSON.stringify({ role }),
      });
    }
    await refreshWorkspaceContext();
    showDashboardMessage("Workspace membership updated.");
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
});

function linkAction(label, action, linkId, danger = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = `row-action${danger ? " danger" : ""}`;
  button.dataset.linkAction = action;
  button.dataset.linkId = String(linkId);
  button.textContent = label;
  return button;
}

function canManageLink(link) {
  return selectedWorkspaceRole === "coordinator"
    || (selectedWorkspaceRole === "member"
      && link.created_by_user_id === workspaceContext?.user_id);
}

function renderLinks() {
  const body = byId("link-rows");
  body.replaceChildren();
  const query = byId("link-search").value.trim().toLowerCase();
  const visibleLinks = currentWorkspaceLinks
    .filter((link) => (
      `${link.title} ${link.alias} ${link.destination_url}`
        .toLowerCase()
        .includes(query)
    ))
    .sort((left, right) => {
      switch (byId("link-sort").value) {
        case "oldest":
          return new Date(left.created_at) - new Date(right.created_at);
        case "title":
          return (left.title || left.alias).localeCompare(right.title || right.alias);
        case "clicks":
          return (right.click_count ?? -1) - (left.click_count ?? -1);
        default:
          return new Date(right.created_at) - new Date(left.created_at);
      }
    });
  byId("links-empty").hidden = currentWorkspaceLinks.length > 0;
  byId("links-no-matches").hidden = currentWorkspaceLinks.length === 0 || visibleLinks.length > 0;
  byId("link-results-count").textContent =
    `${visibleLinks.length} ${visibleLinks.length === 1 ? "link" : "links"}`;
  visibleLinks.forEach((link) => {
    const row = document.createElement("tr");
    const title = document.createElement("td");
    const name = document.createElement("strong");
    name.textContent = link.title || "Untitled link";
    const owner = document.createElement("small");
    owner.textContent = `Created ${new Date(link.created_at).toLocaleDateString()}`;
    title.append(name, document.createElement("br"), owner);
    const aliasCell = document.createElement("td");
    const shortUrl = document.createElement("a");
    shortUrl.className = "link-open";
    shortUrl.href = `${API_BASE}/r/${encodeURIComponent(link.alias)}`;
    shortUrl.target = "_blank";
    shortUrl.rel = "noopener noreferrer";
    shortUrl.textContent = `/${link.alias}`;
    aliasCell.append(shortUrl);
    const destination = document.createElement("td");
    const destinationLink = document.createElement("a");
    destinationLink.className = "link-open";
    destinationLink.href = link.destination_url;
    destinationLink.target = "_blank";
    destinationLink.rel = "noopener noreferrer";
    destinationLink.textContent = link.destination_url;
    destination.append(destinationLink);
    const rateLimit = document.createElement("td");
    rateLimit.textContent = Number.isInteger(link.rate_limit_requests)
      ? `${link.rate_limit_requests} requests`
      : "Unavailable";
    rateLimit.title = "Applied separately per IP and authenticated user";
    const rateWindow = document.createElement("td");
    rateWindow.textContent = Number.isInteger(link.rate_limit_window_seconds)
      ? `${link.rate_limit_window_seconds} seconds`
      : "Unavailable";
    const clicks = document.createElement("td");
    clicks.textContent = link.click_count == null ? "—" : String(link.click_count);
    const qrCell = document.createElement("td");
    const qrImage = document.createElement("img");
    qrImage.src = `${API_BASE}/r/${encodeURIComponent(link.alias)}/qr.svg?v=${Date.now()}`;
    qrImage.alt = `QR code for ${link.alias}`;
    qrImage.className = "link-qr-thumbnail";
    const qrButton = document.createElement("button");
    qrButton.type = "button";
    qrButton.className = "row-action qr-row-button";
    qrButton.dataset.linkAction = "qr";
    qrButton.dataset.linkId = String(link.link_id);
    qrButton.textContent = "View QR";
    qrCell.append(qrImage, qrButton);
    const actions = document.createElement("td");
    const buttons = document.createElement("div");
    buttons.className = "row-actions";
    buttons.append(linkAction("Details", "details", link.link_id));
    if (canManageLink(link)) {
      buttons.append(linkAction("Edit", "edit", link.link_id));
    }
    if (canManageLink(link)) {
      buttons.append(
        linkAction("Share", "share", link.link_id),
        linkAction("Trash", "trash", link.link_id, true),
      );
    }
    actions.append(buttons);
    row.append(
      title,
      aliasCell,
      destination,
      rateLimit,
      rateWindow,
      clicks,
      qrCell,
      actions,
    );
    body.append(row);
  });
  byId("export-links").dataset.workspaceId = String(selectedWorkspaceId || "");
}

byId("link-search").addEventListener("input", renderLinks);
byId("link-sort").addEventListener("change", renderLinks);

function pendingLinkSubmissionKey(workspaceId) {
  return `snip_pending_link_${workspaceId}`;
}

function getPendingLinkSubmission(workspaceId, body) {
  const storageKey = pendingLinkSubmissionKey(workspaceId);
  let pending = null;
  try {
    pending = JSON.parse(sessionStorage.getItem(storageKey) || "null");
  } catch {
    sessionStorage.removeItem(storageKey);
  }

  if (pending?.body === body && typeof pending.key === "string") {
    return pending.key;
  }

  const key = crypto.randomUUID();
  sessionStorage.setItem(storageKey, JSON.stringify({ key, body }));
  return key;
}

byId("create-link-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = formValues(form);
  const requestBody = JSON.stringify({
    workspace_id: selectedWorkspaceId,
    title: values.title.trim(),
    destination_url: values.destination_url.trim(),
    alias: values.alias.trim(),
    rate_limit_requests: Number(values.rate_limit_requests),
    rate_limit_window_seconds: Number(values.rate_limit_window_seconds),
  });
  const storageKey = pendingLinkSubmissionKey(selectedWorkspaceId);
  const idempotencyKey = getPendingLinkSubmission(selectedWorkspaceId, requestBody);
  setBusy(form, true, "Creating link…");
  let created = false;
  try {
    await api("/links", {
      method: "POST",
      token: accessToken,
      headers: { "Idempotency-Key": idempotencyKey },
      body: requestBody,
    });
    created = true;
    const pending = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    if (pending?.key === idempotencyKey) sessionStorage.removeItem(storageKey);
    form.reset();
    await loadWorkspaceData();
    showDashboardMessage("Link created.");
  } catch (error) {
    setMessage(
      byId("link-create-message"),
      created ? "Link created, but the list could not refresh. Reload the workspace." : error.message,
    );
  } finally {
    setBusy(form, false);
  }
});

byId("link-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-link-action]");
  if (!button) return;
  const linkId = Number(button.dataset.linkId);
  const link = currentWorkspaceLinks.find((item) => item.link_id === linkId);
  if (!link) return;
  if (button.dataset.linkAction === "details" || button.dataset.linkAction === "edit") {
    await showLinkDetails(link, button.dataset.linkAction === "edit");
  } else if (button.dataset.linkAction === "qr") {
    showQrDialog(link);
  } else if (button.dataset.linkAction === "share") {
    await showShareDialog(link);
  } else if (button.dataset.linkAction === "trash") {
    if (!window.confirm(`Move "${link.title || link.alias}" to trash?`)) return;
    try {
      await api(`/links/${linkId}`, { method: "DELETE", token: accessToken });
      await loadWorkspaceData();
      showDashboardMessage("Link moved to trash.");
    } catch (error) {
      showDashboardMessage(error.message, "error");
    }
  }
});

function showQrDialog(link) {
  const qrUrl = `${API_BASE}/r/${encodeURIComponent(link.alias)}/qr.svg`;
  byId("qr-dialog-title").textContent = `QR code · ${link.title || link.alias}`;
  byId("qr-dialog-image").src = `${qrUrl}?v=${Date.now()}`;
  byId("qr-dialog-url").textContent = `${API_BASE}/r/${link.alias}`;
  byId("download-qr-dialog").onclick = () => downloadLinkQr(link);
  byId("qr-dialog").showModal();
}

async function showLinkDetails(link, editMode = false) {
  const canManage = canManageLink(link);
  if (editMode && !canManage) editMode = false;
  activeDialogLinkId = link.link_id;
  byId("link-dialog-title").textContent = link.title || "Link details";
  byId("link-detail-message").textContent = "";
  byId("link-edit-form").hidden = !editMode;
  byId("edit-link-title").value = link.title;
  byId("edit-link-destination").value = link.destination_url;
  byId("edit-link-alias").value = link.alias;
  byId("edit-link-rate-limit-requests").value = link.rate_limit_requests;
  byId("edit-link-rate-limit-window").value = link.rate_limit_window_seconds;
  const content = byId("link-detail-content");
  content.replaceChildren();
  const details = document.createElement("dl");
  details.className = "dialog-link-meta";
  const detailItems = [
    ["Short link", `${API_BASE}/r/${link.alias}`],
    ["Destination", link.destination_url],
    ["Clicks", link.click_count == null ? "Not available" : String(link.click_count)],
    [
      "Rate limit",
      `${link.rate_limit_requests} requests per ${link.rate_limit_window_seconds} seconds per IP and authenticated user`,
    ],
    ["Created", new Date(link.created_at).toLocaleString()],
  ];
  detailItems.forEach(([label, value], index) => {
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    if (index < 2) {
      const anchor = document.createElement("a");
      anchor.href = value;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      anchor.textContent = value;
      description.append(anchor);
    } else {
      description.textContent = value;
    }
    details.append(term, description);
  });
  content.append(details);
  const qrSection = document.createElement("section");
  qrSection.className = "link-qr-section";
  const qrHeading = document.createElement("h3");
  qrHeading.textContent = "QR code";
  const qrImage = document.createElement("img");
  qrImage.className = "link-qr-image";
  qrImage.alt = `QR code for ${link.alias}`;
  qrImage.hidden = true;
  const qrStatus = document.createElement("p");
  qrStatus.className = "field-hint";
  qrStatus.textContent = "Loading QR code…";
  const qrButton = document.createElement("button");
  qrButton.type = "button";
  qrButton.className = "row-action";
  qrButton.textContent = "Download QR";
  qrButton.hidden = true;
  qrButton.addEventListener("click", () => downloadLinkQr(link));
  qrSection.append(qrHeading, qrStatus, qrImage, qrButton);
  content.append(qrSection);
  qrImage.src = `${API_BASE}/r/${encodeURIComponent(link.alias)}/qr.svg`;
  qrImage.onload = () => {
    qrStatus.hidden = true;
    qrButton.hidden = false;
  };
  qrImage.onerror = () => {
    qrStatus.textContent = "QR code could not be loaded.";
  };
  qrImage.hidden = false;
  if (!canManage) {
    const editNotice = document.createElement("p");
    editNotice.className = "form-message info";
    editNotice.textContent = selectedWorkspaceRole === "viewer"
      ? "Your Viewer role is read-only. Ask a workspace coordinator to edit this link."
      : "Members can edit only links they created. Ask a workspace coordinator to edit this link.";
    content.append(editNotice);
  }
  if (canManage && !editMode) {
    const edit = linkAction("Edit link", "edit", link.link_id);
    edit.addEventListener("click", () => {
      byId("link-edit-form").hidden = false;
    });
    content.append(edit);
  }
  try {
    const activity = await api(`/links/${link.link_id}/activity`, { token: accessToken });
    const heading = document.createElement("h3");
    heading.textContent = "Recent activity";
    const list = document.createElement("ul");
    list.className = "activity-list";
    activity.forEach((item) => {
      const entry = document.createElement("li");
      const action = document.createElement("span");
      action.textContent = item.action;
      const time = document.createElement("time");
      time.textContent = new Date(item.created_at).toLocaleString();
      entry.append(action, time);
      list.append(entry);
    });
    if (!activity.length) {
      const empty = document.createElement("li");
      empty.textContent = "No activity recorded yet.";
      list.append(empty);
    }
    content.append(heading, list);
  } catch (error) {
    if (error.status !== 403) setMessage(byId("link-detail-message"), error.message);
  }
  byId("link-dialog").showModal();
}

async function downloadLinkQr(link) {
  try {
    const response = await fetch(
      `${API_BASE}/r/${encodeURIComponent(link.alias)}/qr.svg`,
    );
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      throw new Error(detailFromResponse(payload, `QR download failed (${response.status}).`));
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const download = document.createElement("a");
    download.href = url;
    download.download = `${link.alias}-qr.svg`;
    download.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    setMessage(byId("link-detail-message"), error.message);
  }
}

byId("link-edit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const values = formValues(event.currentTarget);
  try {
    await api(`/links/${activeDialogLinkId}`, {
      method: "PATCH",
      token: accessToken,
      body: JSON.stringify({
        title: values.title.trim(),
        destination_url: values.destination_url.trim(),
        alias: values.alias.trim(),
        rate_limit_requests: Number(values.rate_limit_requests),
        rate_limit_window_seconds: Number(values.rate_limit_window_seconds),
      }),
    });
    byId("link-dialog").close();
    await loadWorkspaceData();
    showDashboardMessage("Link updated.");
  } catch (error) {
    setMessage(byId("link-detail-message"), error.message);
  }
});

async function showShareDialog(link) {
  activeDialogLinkId = link.link_id;
  byId("share-message").textContent = "";
  byId("share-link-form").reset();
  try {
    const [viewers, shares] = await Promise.all([
      api(`/links/${link.link_id}/shareable-viewers`, { token: accessToken }),
      api(`/links/${link.link_id}/shares`, { token: accessToken }),
    ]);
    fillUserSelect(
      byId("share-viewer"),
      viewers,
      viewers.length ? "Choose a Viewer" : "No eligible Viewers available",
    );
    renderShares(shares);
    if (!byId("share-dialog").open) byId("share-dialog").showModal();
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
}

function renderShares(shares) {
  const list = byId("share-list");
  list.replaceChildren();
  shares.forEach((share) => {
    const item = document.createElement("li");
    const identity = document.createElement("span");
    identity.textContent = `${share.viewer_name} · ${share.viewer_email}`;
    const shareId = document.createElement("span");
    shareId.className = "share-id";
    shareId.textContent = `Share ID: ${share.share_id}`;
    const expiry = document.createElement("small");
    expiry.textContent = share.expires_at
      ? `Expires ${new Date(share.expires_at).toLocaleDateString()}`
      : "Never expires";
    const replay = document.createElement("code");
    const replayCommand = `python .\\ac19_share_idempotency_test.py --share-id ${share.share_id} --count 10`;
    replay.textContent = replayCommand;
    replay.className = "share-replay-command";
    const copyReplay = document.createElement("button");
    copyReplay.type = "button";
    copyReplay.dataset.copyShareId = String(share.share_id);
    copyReplay.textContent = "Copy replay command";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.dataset.shareId = String(share.share_id);
    remove.textContent = "Remove";
    item.append(identity, shareId, expiry, replay, copyReplay, remove);
    list.append(item);
  });
  if (!shares.length) {
    const empty = document.createElement("li");
    empty.textContent = "This link has not been shared.";
    list.append(empty);
  }
}

byId("share-link-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const values = formValues(event.currentTarget);
  try {
    await api(`/links/${activeDialogLinkId}/shares`, {
      method: "POST",
      token: accessToken,
      body: JSON.stringify({
        viewer_user_id: Number(values.viewer_user_id),
        expires_in_days: values.expires_in_days ? Number(values.expires_in_days) : null,
      }),
    });
    await showShareDialog(
      currentWorkspaceLinks.find((link) => link.link_id === activeDialogLinkId),
    );
    showDashboardMessage("Link shared with the Viewer.");
  } catch (error) {
    setMessage(byId("share-message"), error.message);
  }
});

byId("share-list").addEventListener("click", async (event) => {
  const copyButton = event.target.closest("button[data-copy-share-id]");
  if (copyButton) {
    const command = `python .\\ac19_share_idempotency_test.py --share-id ${copyButton.dataset.copyShareId} --count 10`;
    try {
      await navigator.clipboard.writeText(command);
      setMessage(byId("share-message"), "Replay command copied. Run it from the backend directory.");
    } catch (error) {
      setMessage(byId("share-message"), `Could not copy command: ${error.message}`);
    }
    return;
  }
  const button = event.target.closest("button[data-share-id]");
  if (!button) return;
  try {
    await api(`/links/${activeDialogLinkId}/shares/${button.dataset.shareId}`, {
      method: "DELETE",
      token: accessToken,
    });
    await showShareDialog(
      currentWorkspaceLinks.find((link) => link.link_id === activeDialogLinkId),
    );
    showDashboardMessage("Link share removed.");
  } catch (error) {
    setMessage(byId("share-message"), error.message);
  }
});

async function loadSharedLinks() {
  try {
    const preferences = await api("/notifications/preferences", { token: accessToken });
    byId("link-share-email-enabled").checked = preferences.link_share_email_enabled;
    sharedLinks = await api("/links/shared-with-me", { token: accessToken });
    const list = byId("shared-link-list");
    list.replaceChildren();
    sharedLinks.forEach((link) => {
      const card = document.createElement("article");
      card.className = "shared-link-card";
      const title = document.createElement("h3");
      title.textContent = link.title || link.alias;
      const destination = document.createElement("p");
      destination.textContent = link.destination_url;
      const workspace = document.createElement("p");
      workspace.textContent = `Workspace: ${link.workspace_name || "—"}`;
      const sharedBy = document.createElement("p");
      sharedBy.textContent = `Shared by: ${link.shared_by_name || "—"}`;
      const sharedAt = document.createElement("p");
      sharedAt.textContent = `Shared: ${link.shared_at
        ? new Date(link.shared_at).toLocaleString()
        : "—"}`;
      const expiry = document.createElement("p");
      expiry.className = "share-expiry-info";
      expiry.textContent = link.share_expires_at
        ? `Access expires: ${new Date(link.share_expires_at).toLocaleString()}`
        : "Access does not expire";
      const open = document.createElement("a");
      open.className = "row-action";
      open.href = `${API_BASE}/r/${encodeURIComponent(link.alias)}`;
      open.target = "_blank";
      open.rel = "noopener noreferrer";
      open.textContent = "Open link";
      const clicks = document.createElement("p");
      clicks.textContent = link.click_count == null ? "Stats are not available for shared links." : `${link.click_count} clicks`;
      card.append(title, destination, workspace, sharedBy, sharedAt, expiry, clicks, open);
      list.append(card);
    });
    byId("shared-empty").hidden = sharedLinks.length > 0;
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
}

byId("link-share-email-enabled").addEventListener("change", async (event) => {
  const toggle = event.currentTarget;
  const message = byId("share-email-preference-message");
  const requestedValue = toggle.checked;
  toggle.disabled = true;
  clearMessage(message);
  try {
    const saved = await api("/notifications/preferences", {
      method: "PUT",
      token: accessToken,
      body: JSON.stringify({ link_share_email_enabled: requestedValue }),
    });
    toggle.checked = saved.link_share_email_enabled;
    setMessage(message, saved.link_share_email_enabled
      ? "Share email notifications are on."
      : "Share email notifications are off. In-app notifications will still appear.", "success");
  } catch (error) {
    toggle.checked = !requestedValue;
    setMessage(message, error.message, "error");
  } finally {
    toggle.disabled = false;
  }
});

async function loadTrash() {
  if (!selectedWorkspaceId || selectedWorkspaceRole === "viewer") {
    trashedLinks = [];
    renderTrash();
    return;
  }
  try {
    trashedLinks = await api(
      `/workspaces/${selectedWorkspaceId}/links/trash`,
      { token: accessToken },
    );
    renderTrash();
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
}

function renderTrash() {
  const body = byId("trash-rows");
  body.replaceChildren();
  byId("trash-empty").hidden = trashedLinks.length > 0;
  trashedLinks.forEach((link) => {
    const row = document.createElement("tr");
    const title = document.createElement("td");
    title.textContent = link.title || "Untitled link";
    const alias = document.createElement("td");
    alias.textContent = link.alias;
    const deleted = document.createElement("td");
    deleted.textContent = link.deleted_at
      ? new Date(link.deleted_at).toLocaleString()
      : "";
    const actions = document.createElement("td");
    const restore = linkAction("Restore", "restore", link.link_id);
    actions.append(restore);
    row.append(title, alias, deleted, actions);
    body.append(row);
  });
}

byId("trash-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-link-action='restore']");
  if (!button) return;
  try {
    await api(`/links/${button.dataset.linkId}/restore`, {
      method: "POST",
      token: accessToken,
    });
    await loadTrash();
    await loadWorkspaceData();
    showDashboardMessage("Link restored.");
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
});

byId("export-links").addEventListener("click", async () => {
  if (!selectedWorkspaceId) return;
  try {
    const response = await fetch(
      `${API_BASE}/workspaces/${selectedWorkspaceId}/links/export.csv`,
      { headers: { Authorization: `Bearer ${accessToken}` } },
    );
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      throw new Error(detailFromResponse(payload, `Export failed (${response.status}).`));
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const download = document.createElement("a");
    download.href = url;
    download.download = `workspace-${selectedWorkspaceId}-links.csv`;
    download.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
});

function renderRoles() {
  const roleSelect = byId("member-role");
  const assignableRoles = roles.filter(
    (role) => role.role_name.toLowerCase() !== "admin",
  );
  roleSelect.replaceChildren(new Option("Choose a role", ""));
  assignableRoles.forEach((role) => {
    roleSelect.add(new Option(role.role_name, String(role.role_id)));
  });
  byId("metric-roles").textContent = String(assignableRoles.length);

  const roleList = byId("role-list");
  roleList.replaceChildren();
  roles.forEach((role) => {
    const chip = document.createElement("span");
    chip.className = `role-chip${role.role_name.toLowerCase() === "admin" ? " admin" : ""}`;
    chip.textContent = role.role_name;
    roleList.append(chip);
  });
}

function actionButton(label, action, userId, danger = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = `row-action${danger ? " danger" : ""}`;
  button.dataset.action = action;
  button.dataset.userId = String(userId);
  button.textContent = label;
  return button;
}

function renderUsers() {
  const body = byId("people-rows");
  const query = byId("people-search").value.trim().toLowerCase();
  const roleById = new Map(roles.map((role) => [role.role_id, role]));
  const nonAdminUsers = users.filter(
    (user) => roleById.get(user.role_id)?.role_name.toLowerCase() !== "admin",
  );
  const visibleUsers = nonAdminUsers.filter((user) => (
    `${user.user_name} ${user.email} ${roleById.get(user.role_id)?.role_name || ""} ${user.status}`
      .toLowerCase()
      .includes(query)
  ));

  byId("metric-members").textContent = String(nonAdminUsers.length);
  byId("metric-active").textContent = String(
    nonAdminUsers.filter((user) => user.status === "ACTIVE").length,
  );
  byId("metric-pending").textContent = String(
    nonAdminUsers.filter((user) => user.status === "INVITED").length,
  );
  byId("nav-people-count").textContent = String(nonAdminUsers.length);
  byId("people-total").textContent = `${visibleUsers.length} ${visibleUsers.length === 1 ? "person" : "people"}`;
  body.replaceChildren();
  byId("people-empty").hidden = visibleUsers.length > 0;

  visibleUsers.forEach((user) => {
    const row = document.createElement("tr");
    const personCell = document.createElement("td");
    const person = document.createElement("div");
    person.className = "person-cell";
    const avatar = document.createElement("span");
    avatar.className = "person-avatar";
    avatar.textContent = (user.user_name[0] || "?").toUpperCase();
    const nameWrap = document.createElement("span");
    const name = document.createElement("strong");
    name.textContent = user.user_name;
    const email = document.createElement("small");
    email.textContent = user.email;
    nameWrap.append(name, email);
    person.append(avatar, nameWrap);
    personCell.append(person);

    const roleCell = document.createElement("td");
    const role = document.createElement("span");
    role.className = "role-label";
    role.textContent = roleById.get(user.role_id)?.role_name || "Member";
    roleCell.append(role);

    const statusCell = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = `status-pill status-${user.status.toLowerCase()}`;
    badge.textContent = user.status;
    statusCell.append(badge);

    const actionsCell = document.createElement("td");
    const actions = document.createElement("div");
    actions.className = "row-actions";
    if (user.status === "INVITED") {
      actions.append(
        actionButton("Resend password", "resend", user.user_id),
        actionButton("Send setup link", "setup-link", user.user_id),
        actionButton("Revoke", "revoke", user.user_id, true),
      );
    } else if (user.status === "DISABLED") {
      actions.append(actionButton("Enable", "enable", user.user_id));
    } else if (user.status === "ACTIVE") {
      actions.append(actionButton("Disable", "disable", user.user_id, true));
    } else {
      actions.append(document.createTextNode("—"));
    }
    actionsCell.append(actions);
    row.append(personCell, roleCell, statusCell, actionsCell);
    body.append(row);
  });
}

function showDashboardMessage(text, kind = "success") {
  const message = byId("dashboard-message");
  message.textContent = text;
  message.className = `dashboard-message${kind === "error" ? " error" : kind === "success" ? " success" : ""}`;
}

async function reloadAdminData(messageText = "") {
  const [teamUsers, teamRoles] = await Promise.all([
    api("/users", { token: accessToken }),
    api("/roles", { token: accessToken }),
  ]);
  users = teamUsers;
  roles = teamRoles;
  renderRoles();
  renderUsers();
  if (messageText) showDashboardMessage(messageText);
}

function updateInviteMethodHint() {
  const isSetupLink = byId("member-delivery-method").value === "setup_link";
  byId("member-access-hint").textContent = isSetupLink
    ? "We’ll email a one-time link. The user can set a permanent password within 24 hours."
    : "A temporary password will be generated. Share it securely; the user must change it at first sign-in.";
}

byId("member-delivery-method").addEventListener("change", updateInviteMethodHint);

byId("create-user-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = formValues(form);
  setBusy(form, true, "Creating account…");
  byId("credential-reveal").hidden = true;
  try {
    const response = await api("/users", {
      method: "POST",
      token: accessToken,
      body: JSON.stringify({
        user_name: values.user_name.trim(),
        email: values.email.trim(),
        tenant_id: currentTenantId,
        role_id: Number(values.role_id),
        delivery_method: values.delivery_method,
      }),
    });
    form.reset();
    updateInviteMethodHint();
    if (response.setup_link_sent) {
      await reloadAdminData(`Setup link sent to ${values.email.trim()}. It expires in 24 hours.`);
    } else {
      byId("credential-title").textContent = "Account created";
      byId("credential-value").textContent = response.temporary_password || "";
      byId("credential-reveal").hidden = false;
      await reloadAdminData("Account created. Share the temporary password securely.");
    }
  } catch (error) {
    showDashboardMessage(error.message, "error");
    if (error.status === 503) {
      try {
        await reloadAdminData();
      } catch (refreshError) {
        showDashboardMessage(
          `${error.message} Refresh failed: ${refreshError.message}`,
          "error",
        );
      }
    }
  } finally {
    setBusy(form, false);
  }
});

byId("people-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const { action, userId } = button.dataset;
  const user = users.find((item) => String(item.user_id) === userId);
  if (!user) return;

  const messages = {
    resend: `Generate a new temporary password for ${user.user_name}? The old one will stop working.`,
    "setup-link": `Send a setup link to ${user.user_name}? Any previous setup link or temporary password will stop working.`,
    revoke: `Revoke ${user.user_name}'s pending invitation?`,
    disable: `Disable ${user.user_name}'s account?`,
    enable: `Enable ${user.user_name}'s account?`,
  };
  if (!window.confirm(messages[action])) return;

  button.disabled = true;
  try {
    if (action === "resend") {
      const response = await api(`/users/${userId}/resend-temporary-password`, {
        method: "POST",
        token: accessToken,
      });
      byId("credential-title").textContent = "Temporary password renewed";
      byId("credential-value").textContent = response.temporary_password;
      byId("credential-reveal").hidden = false;
      await reloadAdminData(`A new temporary password was generated for ${user.user_name}.`);
    } else if (action === "setup-link") {
      const response = await api(`/users/${userId}/resend-setup-link`, {
        method: "POST",
        token: accessToken,
      });
      await reloadAdminData(`${response.detail} It expires in 24 hours.`);
    } else if (action === "revoke") {
      await api(`/users/${userId}/revoke-invitation`, {
        method: "POST",
        token: accessToken,
      });
      await reloadAdminData(`Invitation revoked for ${user.user_name}.`);
    } else if (action === "disable") {
      await api(`/users/${userId}`, {
        method: "DELETE",
        token: accessToken,
      });
      await reloadAdminData(`${user.user_name}'s account was disabled.`);
    } else if (action === "enable") {
      await api(`/users/${userId}/enable`, {
        method: "POST",
        token: accessToken,
      });
      await reloadAdminData(`${user.user_name}'s account was enabled.`);
    }
  } catch (error) {
    showDashboardMessage(error.message, "error");
  } finally {
    button.disabled = false;
  }
});

byId("create-role-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = formValues(form);
  setBusy(form, true, "Adding…");
  try {
    await api("/roles", {
      method: "POST",
      token: accessToken,
      body: JSON.stringify({
        tenant_id: currentTenantId,
        role_name: values.role_name.trim(),
      }),
    });
    form.reset();
    await reloadAdminData("Role added to your workspace.");
  } catch (error) {
    showDashboardMessage(error.message, "error");
  } finally {
    setBusy(form, false);
  }
});

byId("people-search").addEventListener("input", renderUsers);
byId("refresh-people").addEventListener("click", async () => {
  try {
    await reloadAdminData("People list refreshed.");
  } catch (error) {
    showDashboardMessage(error.message, "error");
  }
});

byId("copy-credential").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(byId("credential-value").textContent);
    byId("copy-credential").textContent = "Copied";
    setTimeout(() => { byId("copy-credential").textContent = "Copy"; }, 1400);
  } catch {
    showDashboardMessage("Clipboard access is unavailable in this browser.", "error");
  }
});

byId("dismiss-credential").addEventListener("click", () => {
  byId("credential-reveal").hidden = true;
  byId("credential-value").textContent = "";
});

function signOut() {
  localStorage.removeItem(accessTokenKey);
  localStorage.removeItem("snip_user_email");
  accessToken = null;
  passwordChangeToken = null;
  passwordResetToken = null;
  passwordSetupToken = null;
  currentEmail = "";
  currentTenantId = null;
  users = [];
  roles = [];
  isAdmin = false;
  workspaceContext = null;
  workspaces = [];
  selectedWorkspaceId = null;
  selectedWorkspaceRole = null;
  currentWorkspaceLinks = [];
  sharedLinks = [];
  trashedLinks = [];
  activeDialogLinkId = null;
  byId("login-form").reset();
  byId("credential-reveal").hidden = true;
  showAuthShell();
}

byId("signout-button").addEventListener("click", signOut);
byId("topbar-signout").addEventListener("click", signOut);

function handlePasswordLink() {
  const url = new URL(window.location.href);
  passwordResetToken = url.searchParams.get("reset_password");
  passwordSetupToken = url.searchParams.get("setup_password");
  if (!passwordResetToken && !passwordSetupToken) return false;
  passwordResetMode = "link";
  byId("reset-otp-fields").hidden = true;
  byId("reset-otp-code").required = false;
  byId("reset-otp-attempts").hidden = true;

  url.searchParams.delete("reset_password");
  url.searchParams.delete("setup_password");
  window.history.replaceState(
    {},
    "",
    `${url.pathname}${url.search}${url.hash}`,
  );
  byId("reset-new-password").value = "";
  byId("reset-confirm-password").value = "";
  const isSetupLink = Boolean(passwordSetupToken);
  byId("reset-confirm-title").textContent = isSetupLink
    ? "Set your permanent password"
    : "Choose a new password";
  byId("reset-link-eyebrow").textContent = isSetupLink
    ? "FINISH ACCOUNT SETUP"
    : "PASSWORD RESET";
  byId("reset-submit-label").textContent = isSetupLink
    ? "Set password"
    : "Reset password";
  setMessage(
    byId("reset-link-message"),
    isSetupLink
      ? "Setup link detected. Choose your permanent password. The link expires in 24 hours."
      : "Reset link detected. Choose a new password. If this link is expired or used, request a new one.",
    "info",
  );
  showAuthView("reset-confirm");
  return true;
}

async function completeGoogleLogin() {
  const message = byId("login-message");
  clearMessage(message);
  try {
    const response = await api("/login/google/session", {
      credentials: "include",
    });
    accessToken = response.access_token;
    currentEmail = response.email;
    localStorage.setItem(accessTokenKey, accessToken);
    localStorage.setItem("snip_user_email", currentEmail);
    await showDashboard();
  } catch (error) {
    setMessage(message, error.message);
  }
}

function handleGoogleLoginResult() {
  const url = new URL(window.location.href);
  const result = url.searchParams.get("google_login");
  if (!result) return false;

  url.searchParams.delete("google_login");
  window.history.replaceState(
    {},
    "",
    `${url.pathname}${url.search}${url.hash}`,
  );
  authLayout.hidden = false;
  appLayout.hidden = true;
  showAuthView("login");

  if (result === "success") {
    completeGoogleLogin();
  } else {
    const messages = {
      cancelled: "Google sign-in was cancelled.",
      not_allowed: "No active workspace account matches that Google account.",
      failed: "Google sign-in failed. Please try again.",
    };
    setMessage(
      byId("login-message"),
      messages[result] || "Google sign-in failed. Please try again.",
    );
  }
  return true;
}

const googleLoginPending = handleGoogleLoginResult();

if (handlePasswordLink()) {
  authLayout.hidden = false;
  appLayout.hidden = true;
} else if (!googleLoginPending && accessToken && currentEmail) {
  showDashboard();
} else if (!googleLoginPending) {
  showAuthView("signup");
}
