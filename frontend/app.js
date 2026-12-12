const API_BASE = "http://127.0.0.1:8000";
const accessTokenKey = "snip_access_token";

let accessToken = sessionStorage.getItem(accessTokenKey);
let passwordChangeToken = null;
let passwordResetToken = null;
let passwordSetupToken = null;
let passwordResetMode = "link";
let passwordResetEmail = "";
let currentEmail = sessionStorage.getItem("snip_user_email") || "";
let users = [];
let roles = [];
let currentTenantId = null;
let isAdmin = false;

const byId = (id) => document.getElementById(id);
const authLayout = byId("auth-layout");
const appLayout = byId("app-layout");
byId("google-login-button").href = `${API_BASE}/login/google`;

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
    await api("/admin", {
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
    sessionStorage.setItem("snip_user_email", currentEmail);
    if (response.requires_password_change) {
      passwordChangeToken = response.password_change_token;
      byId("new-password").value = "";
      byId("confirm-password").value = "";
      showAuthView("password-change");
      return;
    }

    accessToken = response.access_token;
    sessionStorage.setItem(accessTokenKey, accessToken);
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
    sessionStorage.setItem(accessTokenKey, accessToken);
    sessionStorage.setItem("snip_user_email", currentEmail);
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
  byId("workspace-name").textContent = isAdmin ? "Your workspace" : "Team workspace";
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
    const [teamUsers, teamRoles] = await Promise.all([
      api("/users", { token: accessToken }),
      api("/roles", { token: accessToken }),
    ]);
    users = teamUsers;
    roles = teamRoles;
    const roleById = new Map(roles.map((role) => [role.role_id, role]));
    const signedInUser = users.find(
      (user) => user.email.toLowerCase() === currentEmail.toLowerCase(),
    );
    const signedInRole = signedInUser ? roleById.get(signedInUser.role_id) : null;

    if (signedInUser && signedInRole?.role_name.toLowerCase() === "admin") {
      isAdmin = true;
      currentTenantId = signedInUser.tenant_id;
      setProfile(signedInUser.user_name, signedInUser.email, "Administrator");
      byId("admin-dashboard").hidden = false;
      byId("member-dashboard").hidden = true;
      renderRoles();
      renderUsers();
      message.textContent = "";
      return;
    }

    isAdmin = false;
    setProfile(
      signedInUser?.user_name || displayNameFromEmail(currentEmail),
      currentEmail,
      signedInRole?.role_name || "Team member",
    );
    byId("admin-dashboard").hidden = true;
    byId("member-dashboard").hidden = false;
    message.textContent = "";
  } catch (error) {
    if (error.status === 401) {
      signOut();
      const loginMessage = byId("login-message");
      setMessage(loginMessage, "Your session expired. Please sign in again.");
      return;
    }
    if (error.status === 403) {
      isAdmin = false;
      setProfile(displayNameFromEmail(currentEmail), currentEmail, "Team member");
      byId("admin-dashboard").hidden = true;
      byId("member-dashboard").hidden = false;
      message.textContent = "";
      return;
    }
    message.classList.add("error");
    message.textContent = error.message;
    byId("admin-dashboard").hidden = true;
    byId("member-dashboard").hidden = true;
  }
}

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
  sessionStorage.removeItem(accessTokenKey);
  sessionStorage.removeItem("snip_user_email");
  accessToken = null;
  passwordChangeToken = null;
  passwordResetToken = null;
  passwordSetupToken = null;
  currentEmail = "";
  currentTenantId = null;
  users = [];
  roles = [];
  isAdmin = false;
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
    sessionStorage.setItem(accessTokenKey, accessToken);
    sessionStorage.setItem("snip_user_email", currentEmail);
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
