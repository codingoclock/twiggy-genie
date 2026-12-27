// "Fill demo.veg" on the login page: copies the public sandbox credentials into the form.
// Only .value is set (no HTML is ever built), and the file is served from our own origin.
(function () {
  "use strict";
  const button = document.getElementById("fill-demo");
  const email = document.getElementById("login-email");
  const password = document.getElementById("login-password");
  if (!button || !email || !password) return;
  button.addEventListener("click", () => {
    email.value = button.dataset.email;
    password.value = button.dataset.password;
    password.focus();
  });
})();
