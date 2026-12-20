(function () {
  "use strict";

  /* ---- sidebar toggle (narrow screens) ---- */
  var btn = document.getElementById("menu-toggle");
  var bar = document.getElementById("sidebar");
  if (btn && bar) {
    btn.addEventListener("click", function () {
      var open = bar.classList.toggle("open");
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  /* ---- sidebar list: show the page that is open ---- */
  function showCurrentInList() {
    var area = document.getElementById("list-area");
    var cur = area && area.querySelector("[aria-current=page]");
    if (!cur || area.scrollHeight <= area.clientHeight) return;
    var a = area.getBoundingClientRect(), c = cur.getBoundingClientRect();
    if (c.top < a.top || c.bottom > a.bottom) area.scrollTop += c.top - a.top - (a.height - c.height) / 2;
  }
  window.addEventListener("load", showCurrentInList);

  /* ---- math (KaTeX) ----
     The element text holds the delimiters ($, $$, \( , \[ ) as written. We strip them
     for katex.render and, on failure, put the original text back. */
  var DELIMS = [
    ["$$", "$$", true],
    ["$", "$", false],
    ["\\[", "\\]", true],
    ["\\(", "\\)", false]
  ];
  function renderMathIn(root) {
    if (!window.katex || !root) return;
    var nodes = root.querySelectorAll(".math-inline, .math-block");
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (el.getAttribute("data-math-done")) continue;
      var raw = el.textContent;
      var tex = null, display = false;
      for (var j = 0; j < DELIMS.length; j++) {
        var d = DELIMS[j];
        if (raw.length >= d[0].length + d[1].length &&
            raw.indexOf(d[0]) === 0 && raw.lastIndexOf(d[1]) === raw.length - d[1].length) {
          tex = raw.slice(d[0].length, raw.length - d[1].length);
          display = d[2];
          break;
        }
      }
      if (tex === null) continue;
      try {
        window.katex.render(tex, el, { displayMode: display, throwOnError: true, trust: false });
        el.setAttribute("data-math-done", "1");
      } catch (e) {
        el.textContent = raw;
        el.classList.add("math-failed");
        el.setAttribute("data-math-done", "failed");
      }
    }
  }
  window.omoikaneRenderMath = renderMathIn;
  function initMath() { renderMathIn(document); }
  if (window.katex) { initMath(); } else { window.addEventListener("load", initMath); }
  document.body.addEventListener("htmx:afterSwap", function (e) { renderMathIn(e.target); });

  /* ---- login expired (stage 5) ----
     The server answers a request from HTMX, fetch or an iframe with 401 and no redirect. That
     answer is never put into the page: the text typed stays where it is, a banner says why,
     and the login is done in another tab (the cookie is shared). */
  var banner = document.getElementById("session-banner");
  var bannerText = document.getElementById("session-banner-text");
  var LOGIN_LOST = "ログインが切れました。書いた内容はこの画面に残っています。";
  function showBanner(text) {
    if (!banner) return;
    bannerText.textContent = text || LOGIN_LOST;
    banner.hidden = false;
  }
  function checkSession() {
    return window.fetch("/session", { credentials: "same-origin", cache: "no-store" });
  }
  window.addEventListener("focus", function () {
    if (!banner || banner.hidden) return;
    checkSession().then(function (r) { if (r.status === 204) banner.hidden = true; }, function () {});
  });
  document.body.addEventListener("htmx:beforeSwap", function (e) {
    var xhr = e.detail.xhr;
    if (!xhr) return;
    var url = xhr.responseURL ? new URL(xhr.responseURL, window.location.href).pathname : "";
    if (xhr.status === 401 || url === "/login") {
      e.detail.shouldSwap = false;
      e.detail.isError = false;
      showBanner();
    }
  });

  /* ---- check the login before a form is sent (stage 5) ----
     A form that is sent after the login has expired would replace the screen and the text
     typed would be lost. So the first submit is held, /session is asked, and only when it
     says "logged in" the same form is sent again with the same button (requestSubmit).
     - `data-no-session-check` (login, logout) is sent as it is.
     - While the check runs, and until the page changes after it, the form cannot be sent again. */
  var HOLD_MS = 15000;
  function formSubmitter(e, form) {
    if (e.submitter) return e.submitter;
    var a = document.activeElement;
    return a && a.form === form && a.type === "submit" ? a : null;
  }
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form || form.tagName !== "FORM" || e.defaultPrevented) return;
    if ((form.method || "").toLowerCase() !== "post" || form.hasAttribute("data-no-session-check")) return;
    if (form.__pass) { form.__pass = false; return; }       // the second, real submit
    e.preventDefault();
    e.stopImmediatePropagation();                            // the "unsaved" code below must not see this one
    if (form.__busy) return;                                 // already checking, or already sent
    form.__busy = true;
    var submitter = formSubmitter(e, form);
    var release = function () { form.__busy = false; };
    checkSession().then(function (r) {
      if (r.status === 204) {
        form.__pass = true;
        var download = form.hasAttribute("data-download");
        // A download does not change the page, so the "sent" hold must end by itself (see below).
        if (!download) setTimeout(release, HOLD_MS);         // sent: ignore more clicks for a while
        if (download) watchDownload(form, submitter, release);
        try { form.requestSubmit(submitter || undefined); } catch (err) { form.__pass = false; release(); form.submit(); }
        if (download) form.__started && form.__started();
      } else {
        release();
        showBanner(r.status === 401 ? LOGIN_LOST : "サーバーに接続できませんでした。書いた内容はこの画面に残っています。");
      }
    }, function () {
      release();
      showBanner("サーバーに接続できませんでした。書いた内容はこの画面に残っています。");
    });
  }, true);
  /* ---- download forms (stage 6) ----
     The answer is a file, so the page stays where it is and no pageshow comes. The server sets
     /data/export-state tells when the server has started to send the file for the token we put
     in the form; that ends the hold. If it never does, the hold ends after DOWNLOAD_WAIT_MS. */
  var DOWNLOAD_WAIT_MS = 120000;
  function watchDownload(form, submitter, release) {
    var tokenField = form.querySelector("input[name=dl_token]");
    var bytes = new Uint8Array(12);
    window.crypto.getRandomValues(bytes);
    var token = Array.prototype.map.call(bytes, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
    if (tokenField) tokenField.value = token;
    var status = document.getElementById("export-status");
    var label = submitter ? submitter.textContent : "";
    var timer = null, deadline = null;
    function finish(text) {
      clearInterval(timer); clearTimeout(deadline);
      form.__started = null;
      if (submitter) { submitter.disabled = false; submitter.removeAttribute("aria-busy"); submitter.textContent = label; }
      if (status) { status.textContent = text; status.hidden = false; }
      release();
    }
    form.__started = function () {
      if (submitter) { submitter.disabled = true; submitter.setAttribute("aria-busy", "true"); submitter.textContent = "書き出し中…"; }
      if (status) { status.textContent = "ZIPを作っています。しばらくお待ちください。"; status.hidden = false; }
      var asking = false;
      timer = setInterval(function () {
        if (asking) return;
        asking = true;
        window.fetch("/data/export-state?token=" + token, { credentials: "same-origin", cache: "no-store" })
          .then(function (r) {
            if (r.status === 401) { finish("ログインが切れました。"); showBanner(); return null; }
            return r.text();
          })
          .then(function (t) { asking = false; if (t === "started") finish("ダウンロードを始めました。もう一度書き出すこともできます。"); },
                function () { asking = false; });
      }, 300);
      deadline = setTimeout(function () { finish("応答がありませんでした。もう一度お試しください。"); }, DOWNLOAD_WAIT_MS);
    };
  }
  window.addEventListener("pageshow", function () {
    var forms = document.forms;
    for (var i = 0; i < forms.length; i++) {
      forms[i].__busy = false; forms[i].__pass = false;
      if (forms[i].hasAttribute("data-download")) {
        var b = forms[i].querySelector("button[type=submit]");
        if (b) { b.disabled = false; b.removeAttribute("aria-busy"); }
      }
    }
  });

  /* ---- preview: ignore stale responses ---- */
  var seq = 0;
  document.body.addEventListener("htmx:configRequest", function (e) {
    if (e.detail.path === "/preview") {
      seq += 1;
      e.detail.parameters["seq"] = String(seq);
    }
  });
  document.body.addEventListener("htmx:beforeSwap", function (e) {
    var xhr = e.detail.xhr;
    if (e.detail.pathInfo && e.detail.pathInfo.requestPath === "/preview" && xhr) {
      if (xhr.getResponseHeader("X-Preview-Seq") !== String(seq)) {
        e.detail.shouldSwap = false;
      }
    }
  });

  /* ---- search (sidebar) ----
     - Nothing is searched while an IME composition is open (the text is not decided yet).
     - Every /search request carries a number; an answer that is not for the newest request
       is thrown away, so a slow old answer cannot overwrite a newer list.
     - "Clear" empties the form and restores the plain list without leaving the page.
       Without JavaScript it is an ordinary link to "/". */
  var sform = document.getElementById("search-form");
  if (sform && window.htmx) {
    var sq = document.getElementById("search-q");
    var kchecks = sform.querySelectorAll("input[name=type]");
    var sstatus = document.getElementById("search-status");
    var composing = false, timer = null, sseq = 0;
    // The requests are sent from here (htmx.ajax), so the form itself carries no hx- attributes.
    var fire = function () {
      clearTimeout(timer);
      if (composing) return;
      var qs = new URLSearchParams(new window.FormData(sform)).toString();
      window.htmx.ajax("GET", "/search?" + qs, { target: "#list-area", swap: "innerHTML" });
    };
    var later = function () { clearTimeout(timer); timer = setTimeout(fire, 300); };
    sq.addEventListener("compositionstart", function () { composing = true; clearTimeout(timer); });
    sq.addEventListener("compositionend", function () { composing = false; later(); });
    sq.addEventListener("input", function (e) { if (!composing && !e.isComposing) later(); });
    for (var ki = 0; ki < kchecks.length; ki++) kchecks[ki].addEventListener("change", fire);
    sform.addEventListener("submit", function (e) { e.preventDefault(); fire(); });
    document.getElementById("sidebar").addEventListener("click", function (e) {
      var a = e.target.closest ? e.target.closest("#clear-search") : null;
      if (!a) return;
      e.preventDefault();
      sq.value = "";
      for (var kj = 0; kj < kchecks.length; kj++) kchecks[kj].checked = false;
      composing = false;
      clearTimeout(timer);
      fire();
      sq.focus();
    });
    var isSearch = function (e) {
      var p = (e.detail.pathInfo && e.detail.pathInfo.requestPath) || e.detail.path || "";
      return p.split("?")[0] === "/search";
    };
    document.body.addEventListener("htmx:configRequest", function (e) {
      if (isSearch(e)) { sseq += 1; e.detail.headers["X-Search-Seq"] = String(sseq); sstatus.hidden = true; }
    });
    document.body.addEventListener("htmx:beforeSwap", function (e) {
      var xhr = e.detail.xhr;
      if (xhr && isSearch(e) && xhr.getResponseHeader("X-Search-Seq") !== String(sseq)) {
        e.detail.shouldSwap = false;
      }
    });
    var failed = function (e) {
      if (!isSearch(e)) return;
      if (e.detail && e.detail.xhr && e.detail.xhr.status === 401) return;
      sstatus.textContent = "検索できませんでした。もう一度お試しください。";
      sstatus.hidden = false;
    };
    document.body.addEventListener("htmx:responseError", failed);
    document.body.addEventListener("htmx:sendError", failed);
  }

  /* ---- tabs (editor / preview) ---- */
  var grid = document.querySelector(".editor-grid");
  if (grid) {
    var tabs = document.querySelectorAll(".tabs [data-tab]");
    for (var t = 0; t < tabs.length; t++) {
      tabs[t].addEventListener("click", function () {
        grid.setAttribute("data-tab", this.getAttribute("data-tab"));
        for (var k = 0; k < tabs.length; k++) {
          tabs[k].setAttribute("aria-selected", tabs[k] === this ? "true" : "false");
        }
      });
    }
  }

  /* ---- unsaved-changes warning ----
     beforeunload covers closing/reloading on desktop. iPhone Safari may ignore it, so a
     click on an in-app link also asks with confirm(). When we have asked ourselves, `skip`
     keeps beforeunload from asking a second time. */
  var skip = false;
  function fieldChanged(f) {
    if (f.tagName === "SELECT") {
      for (var i = 0; i < f.options.length; i++) {
        if (f.options[i].selected !== f.options[i].defaultSelected) return true;
      }
      return false;
    }
    return f.value !== f.defaultValue;
  }
  function dirty() {
    if (document.querySelector("[data-unsaved]")) return true;
    var fields = document.querySelectorAll("form[data-guard] input:not([type=hidden]), form[data-guard] textarea, form[data-guard] select");
    for (var i = 0; i < fields.length; i++) {
      if (fieldChanged(fields[i])) return true;
    }
    return false;
  }
  window.addEventListener("beforeunload", function (e) {
    if (!skip && dirty()) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
  window.addEventListener("pageshow", function () { skip = false; });
  document.addEventListener("submit", function (e) {
    // a download leaves the page where it is, so the "unsaved changes" warning must stay on
    if (e.target && e.target.hasAttribute && e.target.hasAttribute("data-download")) return;
    skip = true;
  }, true);
  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest ? e.target.closest("a[href]") : null;
    if (!a) return;
    var href = a.getAttribute("href");
    if (!href || href.charAt(0) === "#" || a.target === "_blank" || a.hasAttribute("download")) return;
    if (a.origin !== window.location.origin) return;
    if (!dirty()) return;
    if (window.confirm("保存されていない変更があります。このページを離れますか？")) {
      skip = true;
    } else {
      e.preventDefault();
    }
  });
})();
