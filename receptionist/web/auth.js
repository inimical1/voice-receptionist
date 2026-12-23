(function () {
  "use strict";

  const tabLogin = document.getElementById("tab-login");
  const tabRegister = document.getElementById("tab-register");
  const loginForm = document.getElementById("login-form");
  const registerForm = document.getElementById("register-form");
  const loginError = document.getElementById("login-error");
  const regError = document.getElementById("reg-error");

  function setMode(mode) {
    // Switches between Sign In and Create Account forms.
    const isLogin = mode === "login";
    loginForm.classList.toggle("hidden", !isLogin);
    registerForm.classList.toggle("hidden", isLogin);
    tabLogin.className = isLogin ? "btn btn-primary" : "btn btn-ghost";
    tabRegister.className = isLogin ? "btn btn-ghost" : "btn btn-primary";
    loginError.textContent = "";
    regError.textContent = "";
  }

  tabLogin.addEventListener("click", () => setMode("login"));
  tabRegister.addEventListener("click", () => setMode("register"));

  if (new URLSearchParams(window.location.search).get("mode") === "register") {
    setMode("register");
  }

  // Redirect signed-in users directly to their personal dashboard.
  fetch("/api/auth/me")
    .then((r) => r.json())
    .then((data) => {
      if (data.authenticated) {
        window.location.href = "/dashboard";
      }
    })
    .catch(() => {});

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    loginError.textContent = "";
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: document.getElementById("login-email").value.trim(),
          password: document.getElementById("login-password").value,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Sign in failed.");
      window.location.href = "/dashboard";
    } catch (err) {
      loginError.textContent = err.message;
    }
  });

  registerForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    regError.textContent = "";
    try {
      const res = await fetch("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          full_name: document.getElementById("reg-name").value.trim(),
          email: document.getElementById("reg-email").value.trim(),
          password: document.getElementById("reg-password").value,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Account creation failed.");
      window.location.href = "/dashboard";
    } catch (err) {
      regError.textContent = err.message;
    }
  });
})();
