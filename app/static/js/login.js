/**
 * Purpose: Controller for the login, openWeightGym SSO sign-in, and first-run admin bootstrap page.
 * Role: page
 * Patterns: structured-errors
 * Depends on: api.js
 * Exposes: none
 * Tests: none
 * Invariants: Never stores plaintext passwords; hides local password form whenever SSO is enabled; redirects to `/` immediately after authentication succeeds.
 */

import { apiRequest, formatErrorMessage } from "./api.js";

const el = (id) => document.getElementById(id);

let mode = "login"; // "login" | "register" | "bootstrap"
let openRegistration = false;
let ssoEnabled = false;

const SSO_ERROR_MESSAGES = {
  access_denied: "Sign-in was cancelled or your openWeightGym group is not allowed to use this app.",
  temporarily_unavailable: "Single sign-on is temporarily unavailable. Please try again shortly.",
  invalid_issuer: "The SSO provider returned an unexpected issuer address.",
  invalid_state: "Your sign-in session expired. Please try signing in again.",
  invalid_id_token: "Could not verify the identity token from openWeightGym.",
  invalid_scope: "Requested SSO scopes are not permitted for this app.",
  account_disabled: "Your account has been disabled by an administrator.",
};

function showError(msg) {
  el("auth-banner-text").textContent = formatErrorMessage(msg, "Authentication failed.");
  el("auth-banner").classList.remove("hidden");
}

function hideError() {
  el("auth-banner").classList.add("hidden");
}

function showInfo(msg) {
  el("auth-info-text").textContent = msg;
  el("auth-info-banner").classList.remove("hidden");
}

function renderMode() {
  const heading = el("auth-heading");
  const subtitle = el("auth-subtitle");
  const submit = el("auth-submit");
  const switchWrap = el("auth-switch-wrap");
  const switchBtn = el("btn-switch-mode");
  const ssoPanel = el("sso-panel");
  const authForm = el("auth-form");

  if (ssoEnabled) {
    heading.textContent = "Single Sign-On";
    subtitle.textContent =
      "Sign in with your openWeightGym account to access your private debate history.";
    ssoPanel.classList.remove("hidden");
    authForm.classList.add("hidden");
    switchWrap.classList.add("hidden");
    return;
  }

  ssoPanel.classList.add("hidden");
  authForm.classList.remove("hidden");

  if (mode === "bootstrap") {
    heading.textContent = "Create Admin Account";
    subtitle.textContent =
      "Welcome to AI-Debate! Create the initial administrator account to get started.";
    submit.textContent = "Create Admin & Continue";
    switchWrap.classList.add("hidden");
  } else if (mode === "register") {
    heading.textContent = "Create Account";
    subtitle.textContent = "Register a personal account to save debates and custom prompts.";
    submit.textContent = "Register";
    switchWrap.classList.remove("hidden");
    switchBtn.textContent = "Already have an account? Sign In";
  } else {
    heading.textContent = "Sign In";
    subtitle.textContent = "Enter your credentials to access your debate workspace.";
    submit.textContent = "Sign In";
    switchWrap.classList.toggle("hidden", !openRegistration);
    switchBtn.textContent = "Need an account? Register";
  }
}

function showQueryNotices() {
  const params = new URLSearchParams(window.location.search);
  const ssoErr = params.get("sso_error");
  const ssoDesc = params.get("sso_error_description");
  if (ssoErr) {
    const friendly = ssoDesc || SSO_ERROR_MESSAGES[ssoErr] || `Single sign-on error: ${ssoErr}`;
    showError(friendly);
  } else if (params.get("logged_out") === "1") {
    showInfo("You have been signed out.");
  }
}

async function init() {
  showQueryNotices();
  try {
    const status = await apiRequest("/api/auth/status");
    if (status.user) {
      window.location.href = "/";
      return;
    }
    ssoEnabled = Boolean(status.sso_enabled);
    openRegistration = Boolean(status.open_registration);
    if (status.sso_login_url) {
      el("btn-sso-login").setAttribute("href", status.sso_login_url);
    }
    mode = status.has_users ? "login" : "bootstrap";
    renderMode();
  } catch (err) {
    showError(err.message);
  }

  el("btn-switch-mode").addEventListener("click", () => {
    hideError();
    mode = mode === "login" ? "register" : "login";
    renderMode();
  });

  el("auth-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    hideError();
    if (ssoEnabled) return;
    const username = el("auth-username").value.trim();
    const password = el("auth-password").value;
    const endpoint = mode === "login" ? "/api/auth/login" : "/api/auth/register";
    try {
      await apiRequest(endpoint, {
        method: "POST",
        body: { username, password },
      });
      window.location.href = "/";
    } catch (err) {
      showError(err.message);
    }
  });
}

init();
