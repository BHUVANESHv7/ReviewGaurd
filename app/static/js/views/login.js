// Sign-in page (editors and reviewers). The session is an HttpOnly cookie set by the server.
import { api } from "../api.js";
import { html, hydrateIcons, icon, mount } from "../util.js";

export function render({ main, message = "", demoMode = false, onSignedIn }) {
  mount(main, html`<section class="login-wrap" aria-labelledby="login-title">
    <form class="card pad-lg stack login-card" id="login-form" novalidate>
      <div class="row">${icon("shield")}<h1 id="login-title" class="t-lg">Sign in to ReviewGuard</h1></div>
      <p class="muted body-sm">Editors manage manuscripts and reviewer selection. Reviewers see their own invitations and declarations.</p>
      ${message ? html`<div class="banner info" role="status">${icon("info")}<p>${message}</p></div>` : ""}
      <div class="field"><label for="lg-user">Username</label>
        <input class="input" id="lg-user" name="username" autocomplete="username" required></div>
      <div class="field"><label for="lg-pass">Password</label>
        <input class="input" id="lg-pass" name="password" type="password" autocomplete="current-password" required></div>
      <p class="field-error" id="lg-err" role="alert" hidden></p>
      <button class="btn btn-primary btn-lg" type="submit">${icon("arrowRight")}Sign in</button>
      ${demoMode ? html`<div class="stack-xs" id="demo-accounts"><span class="label">Demo accounts (demo mode only)</span>
        <div class="stack-xs" id="demo-list"></div></div>` : ""}
    </form>
  </section>`);
  hydrateIcons(main);
  if (demoMode) {
    api.demoUsers().then((users) => {
      const list = main.querySelector("#demo-list");
      if (!list) return;
      mount(list, html`${users.map((u) => html`<button class="btn" type="button" data-demo-user="${u.username}">
        ${icon(u.role === "editor" ? "shield" : "user")}Sign in as ${u.name} (${u.role === "editor" ? (u.is_senior ? "editor-in-chief" : "editor") : "reviewer"})</button>`)}`);
      hydrateIcons(list);
    }).catch(() => {});
    main.addEventListener("click", async (e) => {
      const b = e.target.closest("[data-demo-user]");
      if (!b) return;
      b.disabled = true;
      try { onSignedIn(await api.demoSwitch(b.dataset.demoUser)); } catch (ex) { b.disabled = false; }
    });
  }
  const form = main.querySelector("#login-form");
  const err = main.querySelector("#lg-err");
  form.querySelector("#lg-user").focus();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.hidden = true;
    const btn = form.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const res = await api.login(form.username.value.trim(), form.password.value);
      onSignedIn(res);
    } catch (ex) {
      err.textContent = ex.status === 401 ? "Wrong username or password." : ex.message;
      err.hidden = false;
      btn.disabled = false;
      form.password.select();
    }
  });
}
