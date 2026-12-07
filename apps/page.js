/* The runtime of an IAC App page (apps/page.py renders it; apps/page_server.py serves it).
 *
 * Two jobs, nothing else:
 *  - a <form data-op data-result> sends its named fields to its one operation
 *    and puts the answer in the output it names;
 *  - every .iac-mount is handed to its provider's view: window[data-mount].mount(el,
 *    {props, call}). A view calls operations through `call`, the same door.
 * The server answers only the operations the page itself names.
 */
(function () {
  "use strict";

  function call(op, args) {
    return fetch("api/call", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-IAC-Page": "1"},
      body: JSON.stringify({op: op, args: args || {}})
    }).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) throw new Error(body.error || ("HTTP " + r.status));
        return body.result;
      });
    });
  }

  function show(out, result, failed) {
    if (!out) return;
    out.textContent = "";
    var p = document.createElement(out.dataset.output === "data" ? "pre" : "p");
    if (failed) {
      p.textContent = String(result);
      p.setAttribute("role", "alert");
    } else if (out.dataset.output === "data") {
      p.textContent = JSON.stringify(result && result.data !== undefined ? result.data : result, null, 2);
    } else {
      var r = result || {};
      p.textContent = r.error || r.message || (typeof r.data === "string" ? r.data : JSON.stringify(r.data === undefined ? r : r.data));
      if (r.status === "error") p.setAttribute("role", "alert");
    }
    out.appendChild(p);
  }

  function fields(form) {
    var args = {};
    Array.prototype.forEach.call(form.elements, function (el) {
      if (!el.name || el.type === "submit") return;
      if (el.type === "checkbox") args[el.name] = el.checked;
      else if (el.type === "number") args[el.name] = el.value === "" ? null : Number(el.value);
      else args[el.name] = el.value;
    });
    return args;
  }

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form.dataset || !form.dataset.op) return;
    e.preventDefault();
    var out = document.getElementById(form.dataset.result);
    var button = form.querySelector("[type=submit]");
    if (button) button.disabled = true;
    if (out) { out.textContent = ""; var w = document.createElement("p"); w.textContent = "Working…"; out.appendChild(w); }
    call(form.dataset.op, fields(form))
      .then(function (result) { show(out, result, false); })
      .catch(function (err) { show(out, err.message, true); })
      .then(function () { if (button) button.disabled = false; });
  });

  function mountAll() {
    Array.prototype.forEach.call(document.querySelectorAll(".iac-mount"), function (el) {
      var view = window[el.dataset.mount];
      var props = {};
      try { props = JSON.parse(el.dataset.props || "{}"); } catch (err) { props = {}; }
      if (!view || typeof view.mount !== "function") {
        el.textContent = el.dataset.mount + " did not load, so this part of the page cannot show.";
        el.setAttribute("role", "alert");
        return;
      }
      view.mount(el, {props: props, call: call});
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mountAll);
  else mountAll();
})();
