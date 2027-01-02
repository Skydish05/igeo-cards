// The page's own script: signing in, switching screens, taking a photo, speech.
// Everything else is HTMX attributes in the templates.
"use strict";

// The JWT is kept in localStorage because the API authenticates with a Bearer
// header (no cookies). Trade-off: a script injected by XSS could read it. Jinja
// autoescaping and loading no third-party scripts limit that; moving to an
// HttpOnly cookie would also need CSRF protection.
const TOKEN_KEY = "igeo_cards_token";
const $ = (id) => document.getElementById(id);

// ---- Errors ----

function showError(message) {
  $("error").textContent = message;
  $("error").classList.toggle("hidden", !message);
}
// It can cover a close button, so a tap puts it away.
$("error").addEventListener("click", () => showError(""));

// FastAPI errors are {"detail": "..."} or, for 422, {"detail": [{msg, ...}]}.
async function errorMessage(response) {
  try {
    const body = await response.json();
    if (Array.isArray(body.detail)) return body.detail.map((e) => e.msg).join("; ");
    if (body.detail) return body.detail;
  } catch (_) { /* not JSON: an error page from Nginx, which has its own limits */ }
  if (response.status === 413) return "This photo is too large. The limit is 5 MB.";
  if (response.status === 429) return "That was a lot of tries. Wait a minute, then try again.";
  return `Something went wrong (error ${response.status}). Try again in a minute.`;
}

const OFFLINE = "Could not reach the server. Check your connection and try again.";

// ---- Screens ----

const SCREENS = {
  out: ["welcome", "login", "signup"],
  in: ["today", "cards", "card", "review", "new"],
};
const WITH_MENU = ["today", "cards"];  // the others are one task, with a close button
let loggedIn = false;
let screen = null;
let deckScroll = 0;
history.scrollRestoration = "manual";  // showScreen() decides, not the browser

// Shows the screen named in the address, e.g. #today, or #card/12 for one card.
// An unknown name, or one for the other sign-in state, falls back to the first.
function showScreen() {
  const names = loggedIn ? SCREENS.in : SCREENS.out;
  const previous = screen;
  if (previous === "cards") deckScroll = window.scrollY;
  const [name, cardId] = location.hash.slice(1).split("/");
  const canShow = names.includes(name)
    // "new" needs a photo, which a reloaded page no longer has.
    && (name !== "new" || $("photo").src)
    && (name !== "card" || /^\d+$/.test(cardId));
  screen = canShow ? name : names[0];

  const sectionId = `screen-${["login", "signup"].includes(screen) ? "auth" : screen}`;
  document.querySelectorAll("[data-screen]").forEach((s) => { s.hidden = s.id !== sectionId; });
  $("menu").hidden = !WITH_MENU.includes(screen);
  $("menu").querySelectorAll("a").forEach((link) => {
    if (link.hash === `#${screen}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  document.querySelectorAll("details[open]").forEach((d) => {
    if (d.closest("header")) d.open = false;  // the account menu
  });
  if (sectionId === "screen-auth") setUpAuthForm(screen === "signup");
  showError("");
  // Closing a card returns to the same place in the deck, with the pages that
  // "Show more" added. A card that was removed has emptied it (see below).
  if (screen === "cards" && previous === "card" && $("deck").childElementCount) {
    window.scrollTo(0, deckScroll);
    return;
  }
  window.scrollTo(0, 0);
  if (screen === "card") {
    $("card-detail").replaceChildren();  // not the last card while this one loads
    htmx.ajax("GET", `/cards/${cardId}`, "#card-detail");
  }
  // Sections that show server data listen for this (hx-trigger="show").
  $(sectionId).querySelectorAll('[hx-trigger^="show"]').forEach((s) => htmx.trigger(s, "show"));
}

function goTo(name, { replace = false } = {}) {
  if (replace) history.replaceState(null, "", `#${name}`);
  else if (location.hash !== `#${name}`) { location.hash = name; return; }  // -> hashchange
  showScreen();
}
window.addEventListener("hashchange", showScreen);

// ---- Signing in ----

function setUpAuthForm(isNew) {
  $("auth-title").textContent = isNew ? "Create an account" : "Log in";
  $("auth-submit").textContent = isNew ? "Create my account" : "Log in";
  $("auth-switch").textContent = isNew ? "I already have an account" : "Create an account instead";
  $("auth-switch").href = isNew ? "#login" : "#signup";
  $("invite-field").hidden = $("password-hint").hidden = !isNew;
  // Lets a password manager offer a new password, or the saved one.
  $("auth-form").elements.password.autocomplete = isNew ? "new-password" : "current-password";
}

// Checks the saved token, then shows the right screen.
async function start() {
  const token = localStorage.getItem(TOKEN_KEY);
  loggedIn = Boolean(token);
  if (token) {
    try {
      const me = await fetch("/me", { headers: { Authorization: `Bearer ${token}` } });
      if (me.status === 401) {  // expired or invalid
        localStorage.removeItem(TOKEN_KEY);
        loggedIn = false;
      } else if (me.ok) {
        $("whoami").textContent = (await me.json()).email;
      }
    } catch (_) {
      // Offline, or the server is restarting: that's no reason to log anyone
      // out. The screen's own request shows the error.
    }
  }
  showScreen();
}

function postJson(url, body) {
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

$("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  showError("");
  const form = new FormData(event.target);
  const credentials = { email: form.get("email"), password: form.get("password") };
  $("auth-submit").disabled = true;
  try {
    if (screen === "signup") {
      const registered = await postJson("/auth/register", {
        ...credentials,
        invite_code: form.get("invite_code") || null,
      });
      if (!registered.ok) return showError(await errorMessage(registered));
    }
    const login = await postJson("/auth/login", credentials);
    if (!login.ok) return showError(await errorMessage(login));
    localStorage.setItem(TOKEN_KEY, (await login.json()).access_token);
    event.target.reset();
    history.replaceState(null, "", "#today");  // so "back" doesn't return to this form
    await start();
  } catch (_) {
    showError(OFFLINE);
  } finally {
    $("auth-submit").disabled = false;
  }
});

function logOut() {
  localStorage.removeItem(TOKEN_KEY);
  loggedIn = false;
  // Nothing of this account may stay on a shared phone.
  for (const id of ["result", "deck", "card-detail", "review-card", "today-summary", "streak", "whoami"]) $(id).replaceChildren();
  URL.revokeObjectURL($("photo").src);
  $("photo").removeAttribute("src");
}
$("logout").addEventListener("click", () => {
  logOut();
  goTo("welcome", { replace: true });
});

// ---- Taking a photo ----

const isPhotoForm = (element) => element.id.startsWith("photo-");

document.body.addEventListener("click", (event) => {
  const button = event.target.closest("[data-photo]");
  if (button) $(`photo-${button.dataset.photo}`).elements.file.click();
});

document.body.addEventListener("htmx:beforeRequest", (event) => {
  const form = event.detail.elt;
  if (!isPhotoForm(form)) return;
  const photo = form.elements.file.files[0];
  // HTMX already holds the file. Without a reset, choosing the same photo again
  // would not count as a change, and nothing would happen.
  form.reset();
  if (!photo) return event.preventDefault();
  URL.revokeObjectURL($("photo").src);
  $("photo").src = URL.createObjectURL(photo);
  $("result").replaceChildren();
  goTo("new");
  if (photo.size > Number(form.dataset.maxBytes)) {
    // Said here rather than after uploading all of it on a phone connection.
    event.preventDefault();
    photoFailed("This photo is too large. The limit is 5 MB.");
  }
});

function photoFailed(message) {
  const notice = $("photo-failed").content.cloneNode(true);
  notice.querySelector("[data-message]").textContent = message;
  $("result").replaceChildren(notice);
}

// ---- HTMX requests ----

// Attach the JWT to every HTMX request.
document.body.addEventListener("htmx:configRequest", (event) => {
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) event.detail.headers["Authorization"] = `Bearer ${token}`;
  showError("");
});

// One error is meant to be shown in place: a photo we couldn't recognize is a 422
// whose HTML body asks the user to pick a word. Other 422s (validation errors)
// are JSON, so the content type tells them apart.
document.body.addEventListener("htmx:beforeSwap", (event) => {
  const xhr = event.detail.xhr;
  if (xhr.status === 422 && (xhr.getResponseHeader("Content-Type") || "").startsWith("text/html")) {
    event.detail.shouldSwap = true;
    event.detail.isError = false;
  }
});

// A failed photo is explained on its own screen; anything else, or a photo whose
// screen was left, in the bar at the top.
function requestFailed(event, message) {
  if (isPhotoForm(event.detail.elt) && screen === "new") return photoFailed(message);
  // A card that can't be opened (removed on another device, or offline) would
  // leave an empty screen, so go back to the deck and say why there.
  if (screen === "card" && !$("card-detail").childElementCount) goTo("cards", { replace: true });
  showError(message);
}

// HTMX doesn't swap 4xx/5xx responses; show the API's message instead.
document.body.addEventListener("htmx:responseError", async (event) => {
  const xhr = event.detail.xhr;
  if (xhr.status === 401) {  // the token expired while the page was open
    logOut();
    return goTo("login", { replace: true });
  }
  requestFailed(event, await errorMessage(new Response(xhr.responseText, { status: xhr.status })));
});
document.body.addEventListener("htmx:sendError", (event) => requestFailed(event, OFFLINE));

// A removed card must not stay in the deck that closing it returns to.
document.body.addEventListener("htmx:afterRequest", (event) => {
  if (event.detail.successful && event.detail.requestConfig.verb === "delete") $("deck").replaceChildren();
});

// ---- Photos on cards ----

// A photo that can't be loaded (its link expired, or S3 has a problem) gives way
// to what the card shows without one. "error" doesn't bubble, hence the capture.
document.addEventListener("error", (event) => {
  const picture = event.target.closest?.("[data-card-photo]");
  if (!picture) return;
  picture.nextElementSibling.hidden = false;
  picture.remove();
}, true);

// ---- Speech ----

// Pronunciation (PLAN.md version 1): the browser's own speech synthesis, so no
// TTS service, cost or stored audio. Quality depends on the device's Korean
// voice. Without one the browser would read Korean with another language's
// voice, or say nothing, so the buttons stay hidden instead.
const speech = window.speechSynthesis;
let koreanVoice = null;
function findKoreanVoice() {
  // Some Android browsers report "ko_KR" instead of "ko-KR".
  koreanVoice = speech.getVoices().find((v) => /^ko([-_]|$)/i.test(v.lang)) || null;
  document.body.classList.toggle("can-speak", Boolean(koreanVoice));
}
if (speech) {
  // Chrome loads voices asynchronously: getVoices() is often empty at first,
  // and "voiceschanged" fires once they are ready.
  findKoreanVoice();
  speech.addEventListener("voiceschanged", findKoreanVoice);
}

// One handler for every Listen button, including ones swapped in later.
document.body.addEventListener("click", (event) => {
  const button = event.target.closest("[data-speak]");
  if (!button || !koreanVoice) return;
  speech.cancel();  // a second tap restarts instead of queueing behind the first
  const utterance = new SpeechSynthesisUtterance(button.dataset.speak);
  utterance.lang = "ko-KR";
  utterance.voice = koreanVoice;
  utterance.rate = 0.85;  // a little slower than normal speech, for a learner
  speech.speak(utterance);
});

// After HTMX has read the page (it registered for this event first), so the
// first screen's "show" event finds it listening.
document.addEventListener("DOMContentLoaded", start);
