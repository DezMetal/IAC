/* IAC Builder. Plain JS over /api/* (server.py -> api.py).
   One form component, built from an operation's own parameter schema, serves
   the step inspector, "Call one operation" and "New IAC App", so none of them
   can drift from what the registry says. */
(function () {
  'use strict';

  // ── helpers ───────────────────────────────────────────────────────────
  var $ = function (id) { return document.getElementById(id); };
  var NESTED = ['steps', 'then', 'else'];

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function el(tag, cls, html) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }
  function pretty(v) { try { return JSON.stringify(v, null, 2); } catch (e) { return String(v); } }

  function api(path, body) {
    var opts = body === undefined ? {} : {
      method: 'POST', body: JSON.stringify(body),
      headers: { 'Content-Type': 'application/json', 'X-IAC-Builder': '1' }
    };
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return { error: 'The builder answered ' + r.status + ' with no JSON.' }; })
        .then(function (data) {
          if (!r.ok) { var err = new Error(data.error || ('HTTP ' + r.status)); err.data = data; throw err; }
          return data;
        });
    });
  }

  function state(target, kind, text) {
    var dot = kind === 'ok' ? '' : kind === 'error' ? ' dss-dot--error' : ' dss-dot--warning';
    target.innerHTML = text ? '<span class="dss-dot' + dot + '"></span> ' + esc(text) : '';
  }

  // A failed operation says so in its own result: status "error", an error
  // key, or ok false. Anything else is taken at its word.
  function failed(result) {
    if (!result || typeof result !== 'object') return false;
    return result.status === 'error' || result.ok === false || (result.error != null && result.error !== '');
  }

  function resultBlock(title, result, extra) {
    var bad = failed(result);
    var box = el('div', 'ib-result ' + (bad ? 'is-failed' : 'is-ok'));
    var msg = result && (result.message || result.error);
    box.innerHTML = '<header><strong>' + esc(title) + '</strong>' +
      (msg ? '<em>' + esc(String(msg).slice(0, 240)) + '</em>' : '') +
      (extra ? '<span>' + esc(extra) + '</span>' : '') + '</header>' +
      '<pre>' + esc(pretty(result)) + '</pre>';
    return box;
  }
  function errorBlock(title, e) {
    var box = el('div', 'ib-result is-failed');
    box.innerHTML = '<header><strong>' + esc(title) + '</strong></header><pre>' + esc(e.message || e) + '</pre>';
    return box;
  }

  // ── the registry ──────────────────────────────────────────────────────
  var OPS = {};          // op name -> schema
  var OPLIST = [];
  var BUILTIN = {};      // bare name the runner answers itself -> core.* twin

  // The schema a step's operation takes: its own, or for a runner built-in
  // (log, push, ...) its registered core.* twin's; {} for a built-in with
  // none. undefined means this host cannot run it.
  function opSchema(op) {
    if (OPS[op]) return OPS[op];
    if (op in BUILTIN) return BUILTIN[op] && OPS[BUILTIN[op]] ? OPS[BUILTIN[op]] : { op: op, parameters: {}, ports: [], builtin: true };
    return undefined;
  }

  function loadRegistry() {
    return api('/api/operations').then(function (d) {
      OPLIST = d.operations; OPS = {}; BUILTIN = d.builtins || {};
      d.operations.forEach(function (o) { OPS[o.op] = o; });
      state($('ib-reg'), 'ok', d.count + ' operations in ' + Object.keys(d.domains).length + ' domains');
      renderOpList(''); fillCallOps(); renderNewAppForm();
    }).catch(function (e) { state($('ib-reg'), 'error', 'registry not readable: ' + e.message); });
  }

  // ── a form from a parameter schema ────────────────────────────────────
  // fields: one per property, typed by the schema. Nested-plan arrays are
  // ports on the canvas, so `skip` leaves them out of a step's form.
  function schemaForm(form, schema, values, skip) {
    form.innerHTML = '';
    var props = (schema && schema.properties) || {};
    var required = (schema && schema.required) || [];
    var names = Object.keys(props).filter(function (k) { return !(skip || []).includes(k); });
    if (!names.length) { form.appendChild(el('p', 'ib-hint', 'This operation takes no arguments.')); return; }
    names.forEach(function (name) {
      var p = props[name] || {};
      var id = 'f-' + Math.random().toString(36).slice(2);
      var field = el('div', 'dss-field');
      var label = '<label for="' + id + '">' + esc(name) +
        (required.includes(name) ? ' <span class="ib-req">required</span>' : '') + '</label>';
      var v = values && name in values ? values[name] : undefined;
      var input;
      if (p.type === 'boolean') {
        field.innerHTML = '<label class="ib-check"><input type="checkbox" id="' + id + '"> ' + esc(name) + '</label>';
        input = field.querySelector('input'); input.checked = v === undefined ? !!p.default : !!v;
      } else if (Array.isArray(p.enum)) {
        field.innerHTML = label;
        input = el('select', 'dss-select'); input.id = id;
        input.appendChild(new Option('', ''));
        p.enum.forEach(function (o) { input.appendChild(new Option(String(o), String(o))); });
        input.value = v === undefined ? (p.default == null ? '' : String(p.default)) : String(v);
        field.appendChild(input);
      } else if (p.type === 'object' || p.type === 'array') {
        field.innerHTML = label;
        input = el('textarea', 'dss-textarea ib-code'); input.id = id; input.spellcheck = false;
        input.style.minHeight = '5rem';
        input.value = v === undefined ? '' : pretty(v);
        input.placeholder = p.type === 'array' ? '[ ]  (JSON)' : '{ }  (JSON)';
        field.appendChild(input);
      } else {
        field.innerHTML = label;
        input = el('input', 'dss-input'); input.id = id;
        input.type = (p.type === 'integer' || p.type === 'number') ? 'text' : 'text';
        input.value = v === undefined ? '' : (typeof v === 'string' ? v : JSON.stringify(v));
        if (p.default != null) input.placeholder = 'default: ' + p.default;
        field.appendChild(input);
      }
      input.dataset.name = name; input.dataset.type = p.type || 'string';
      if (p.description) field.appendChild(el('small', 'ib-field-help', esc(p.description)));
      form.appendChild(field);
    });
  }

  // The values a form holds, typed. An empty field is left out (the
  // operation's own default applies); a bad JSON field is an error, said.
  function formValues(form) {
    var out = {}, errors = [];
    form.querySelectorAll('[data-name]').forEach(function (input) {
      var name = input.dataset.name, type = input.dataset.type;
      if (type === 'boolean') { out[name] = input.checked; return; }
      var raw = input.value;
      if (raw === '') return;
      if (type === 'object' || type === 'array') {
        try { out[name] = JSON.parse(raw); } catch (e) { errors.push(name + ' is not valid JSON'); }
      } else if ((type === 'integer' || type === 'number') && /^-?\d+(\.\d+)?$/.test(raw.trim())) {
        out[name] = Number(raw);
      } else { out[name] = raw; }
    });
    return { values: out, errors: errors };
  }

  // ── views ─────────────────────────────────────────────────────────────
  function showView(name) {
    document.querySelectorAll('.ib-mode').forEach(function (b) { b.setAttribute('aria-selected', String(b.dataset.view === name)); });
    document.querySelectorAll('.ib-view').forEach(function (v) { v.hidden = v.dataset.view !== name; });
    if (name === 'apps' && !appsLoaded) loadApps();
    if (name === 'agents' && !agentsChecked) agentsStatus();
    if (name === 'pipelines') drawWires();
    try { localStorage.setItem('iac-builder.view', name); } catch (e) {}
  }
  function showTab(name) {
    document.querySelectorAll('.ib-tab').forEach(function (b) { b.setAttribute('aria-selected', String(b.dataset.tab === name)); });
    document.querySelectorAll('.ib-pane').forEach(function (p) { p.hidden = p.dataset.tab !== name; });
    if (name === 'plan') $('pl-plan').textContent = pretty(compile());
  }

  // ════════════════════════════════════════════════════════════════════
  // PIPELINES
  // ════════════════════════════════════════════════════════════════════
  var nodes = [];        // {id, op, args, x, y, el}
  var wires = [];        // {from, port, to}   port: next | steps | then | else
  var nextId = 1;
  var selected = null;
  var NEW_PIPELINE = function () { return { iac_version: '2.0', source: 'iac-builder', plan: [] }; };
  var doc = { name: '', stamp: null, envelope: { iac_version: '2.0', source: 'iac-builder' } };   // what is not the plan
  var dirty = false;

  function markDirty(on) {
    dirty = on !== false;
    $('pl-name').classList.toggle('is-dirty', dirty);
    saveDraft();
  }

  function renderOpList(q) {
    var list = $('op-list'); list.innerHTML = '';
    q = (q || '').toLowerCase();
    var byDomain = {};
    OPLIST.forEach(function (o) {
      if (q && (o.op + ' ' + (o.description || '')).toLowerCase().indexOf(q) < 0) return;
      (byDomain[o.domain] = byDomain[o.domain] || []).push(o);
    });
    Object.keys(byDomain).sort().forEach(function (d) {
      var det = el('details', 'ib-domain'); det.open = !!q;
      det.appendChild(el('summary', '', esc(d) + ' · ' + byDomain[d].length));
      byDomain[d].forEach(function (o) {
        var b = el('button', 'ib-op', esc(o.op) + '<small>' + esc(o.description || '') + '</small>');
        b.type = 'button'; b.title = o.description || o.op;
        b.addEventListener('click', function () { addStep(o.op); });
        det.appendChild(b);
      });
      list.appendChild(det);
    });
    if (!list.children.length) list.appendChild(el('p', 'ib-hint', 'No operation matches.'));
  }

  function addStep(op) {
    var c = $('canvas');
    var last = selected || nodes[nodes.length - 1];
    var x = last ? last.x + 260 : c.scrollLeft + 60;
    var y = last ? last.y : c.scrollTop + 60;
    var n = makeNode(op, {}, x, y);
    if (last && !wires.some(function (w) { return w.from === last.id && w.port === 'next'; })) {
      wires.push({ from: last.id, port: 'next', to: n.id });
    }
    select(n); drawWires(); markDirty();
  }

  function portsOf(op) {
    var s = opSchema(op);
    return ['next'].concat(s ? s.ports || [] : []);
  }

  // A step is more than op and args: `on_error`, `_why`, `_phase` and any
  // other key it carries are kept, in their order, and written back.
  function stepParts(step) {
    var extra = {}, order = Object.keys(step || {});
    order.forEach(function (k) { if (k !== 'op' && k !== 'args') extra[k] = step[k]; });
    if (order.indexOf('op') < 0) order.unshift('op');
    if (order.indexOf('args') < 0) order.splice(order.indexOf('op') + 1, 0, 'args');
    return { extra: JSON.parse(JSON.stringify(extra)), order: order };
  }

  function makeNode(op, args, x, y, id, parts) {
    parts = parts || stepParts({ op: op, args: {} });
    var n = { id: id || nextId++, op: op, args: args || {}, x: Math.max(0, x), y: Math.max(0, y),
              extra: parts.extra, order: parts.order };
    nextId = Math.max(nextId, n.id + 1);
    var missing = !opSchema(op);
    var div = el('div', 'ib-node' + (missing ? ' is-missing' : ''));
    // Weave's node: the card inside carries the surface and notch; the
    // unclipped wrapper carries position, ports and glows.
    div.innerHTML = '<div class="ib-node-card dss-card dss-card--solid"><div class="ib-node-head"><strong title="' + esc(op) + '">' + esc(op) + '</strong>' +
      '<button class="ib-node-x" type="button" title="Remove this step" aria-label="Remove">×</button></div>' +
      '<div class="ib-node-body"></div></div><span class="ib-port ib-port--in" title="in"></span>';
    var ports = portsOf(op);
    ports.forEach(function (p, i) {
      var top = 10 + i * 22;
      var dot = el('span', 'ib-port ib-port--out'); dot.style.top = top + 'px'; dot.dataset.port = p; dot.title = p;
      div.appendChild(dot);
      if (ports.length > 1) { var lab = el('span', 'ib-port-label', esc(p)); lab.style.top = top + 'px'; div.appendChild(lab); }
    });
    div.style.minHeight = (34 + ports.length * 22) + 'px';
    n.el = div;
    $('nodes').appendChild(div);
    place(n); summarize(n);
    div.addEventListener('pointerdown', function (ev) {
      if (ev.target.classList.contains('ib-port') || ev.target.classList.contains('ib-node-x')) return;
      select(n); dragNode(n, ev);
    });
    div.querySelector('.ib-node-x').addEventListener('click', function () { removeNode(n); });
    div.querySelectorAll('.ib-port--out').forEach(function (dot) {
      dot.addEventListener('pointerdown', function (ev) { ev.stopPropagation(); dragWire(n, dot.dataset.port, ev); });
    });
    nodes.push(n);
    $('canvas-empty').hidden = true;
    return n;
  }

  function place(n) { n.el.style.left = n.x + 'px'; n.el.style.top = n.y + 'px'; }

  function summarize(n) {
    var body = n.el.querySelector('.ib-node-body');
    if (!opSchema(n.op)) { body.textContent = 'not an operation on this host'; return; }
    var bits = Object.keys(n.args).filter(function (k) { return !NESTED.includes(k); }).map(function (k) {
      var v = n.args[k]; return k + ': ' + (typeof v === 'string' ? v : JSON.stringify(v));
    });
    body.textContent = bits.join(' · ') || 'no arguments set';
    body.title = bits.join('\n');
  }

  function removeNode(n) {
    wires = wires.filter(function (w) { return w.from !== n.id && w.to !== n.id; });
    nodes = nodes.filter(function (m) { return m !== n; });
    n.el.remove();
    if (selected === n) select(null);
    $('canvas-empty').hidden = nodes.length > 0;
    drawWires(); markDirty();
  }

  function select(n) {
    selected = n;
    nodes.forEach(function (m) { m.el.classList.toggle('is-selected', m === n); });
    renderStepPane();
  }

  function renderStepPane() {
    var pane = $('step-pane'); pane.innerHTML = '';
    var n = selected;
    if (!n) { pane.appendChild(el('p', 'ib-hint', 'Select a step to see and change its arguments.')); return; }
    var s = opSchema(n.op);
    pane.appendChild(el('p', '', '<strong>' + esc(n.op) + '</strong>'));
    if (!s) {
      pane.appendChild(el('p', 'ib-hint', 'This host has no operation called ' + esc(n.op) +
        '. The step is kept as it was written, so nothing is lost; Validate and Run refuse it until the operation exists here.'));
      pane.appendChild(el('pre', 'ib-code ib-pre', esc(pretty({ args: n.args, options: n.extra }))));
      return;
    }
    if (s.description) pane.appendChild(el('p', 'ib-hint', esc(s.description)));
    var form = el('form'); pane.appendChild(form);
    schemaForm(form, s.parameters, n.args, NESTED);
    var opt = el('div', 'dss-field');
    opt.innerHTML = '<label>Step options (JSON): what the runner reads beside the arguments, such as on_error, and notes such as _why</label>';
    var optBox = el('textarea', 'dss-textarea ib-code'); optBox.style.minHeight = '5rem'; optBox.spellcheck = false;
    optBox.value = pretty(n.extra || {}); opt.appendChild(optBox); form.appendChild(opt);
    var apply = el('button', 'dss-button dss-button--sm', 'Apply'); apply.type = 'submit';
    var note = el('span', 'dss-status');
    var row = el('div', 'ib-row'); row.appendChild(apply); row.appendChild(note); form.appendChild(row);
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var got = formValues(form);
      var extra;
      try { extra = JSON.parse(optBox.value || '{}'); if (!extra || typeof extra !== 'object' || Array.isArray(extra)) throw new Error('an object'); }
      catch (e) { got.errors.push('step options must be a JSON object'); }
      if (got.errors.length) { state(note, 'error', got.errors.join('; ')); return; }
      delete extra.op; delete extra.args;
      n.extra = extra; Object.keys(extra).forEach(function (k) { if (n.order.indexOf(k) < 0) n.order.push(k); });
      NESTED.forEach(function (k) { if (k in n.args && (s.ports || []).includes(k)) got.values[k] = n.args[k]; });
      n.args = got.values; summarize(n); markDirty();
      state(note, 'ok', 'applied');
    });
  }

  // dragging a step
  function dragNode(n, ev) {
    var sx = ev.clientX, sy = ev.clientY, ox = n.x, oy = n.y, moved = false;
    n.el.setPointerCapture(ev.pointerId);
    function move(e) {
      n.x = Math.max(0, ox + e.clientX - sx); n.y = Math.max(0, oy + e.clientY - sy);
      moved = true; place(n); drawWires();
    }
    function up() {
      n.el.removeEventListener('pointermove', move); n.el.removeEventListener('pointerup', up);
      if (moved) markDirty();
    }
    n.el.addEventListener('pointermove', move); n.el.addEventListener('pointerup', up);
  }

  // drawing a wire from an out-port to another step's in-port
  function dragWire(n, port, ev) {
    var svg = $('wires'), live = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    live.classList.add('is-live'); svg.appendChild(live);
    var start = portXY(n, port);
    var canvas = $('canvas');
    function at(e) {
      var r = canvas.getBoundingClientRect();
      return { x: e.clientX - r.left + canvas.scrollLeft, y: e.clientY - r.top + canvas.scrollTop };
    }
    function targetOf(e) {
      var t = document.elementFromPoint(e.clientX, e.clientY);
      if (!t || !t.classList.contains('ib-port--in')) return null;
      return nodes.find(function (m) { return m.el.contains(t); }) || null;
    }
    function move(e) {
      var p = at(e); live.setAttribute('d', curve(start, p));
      document.querySelectorAll('.ib-port--in.is-target').forEach(function (d) { d.classList.remove('is-target'); });
      var t = targetOf(e); if (t && t !== n) t.el.querySelector('.ib-port--in').classList.add('is-target');
    }
    function up(e) {
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up);
      live.remove();
      document.querySelectorAll('.ib-port--in.is-target').forEach(function (d) { d.classList.remove('is-target'); });
      var t = targetOf(e);
      if (!t || t === n) return;
      // one wire per port: a nested port or `next` leads to one first step
      wires = wires.filter(function (w) { return !(w.from === n.id && w.port === port); });
      wires = wires.filter(function (w) { return w.to !== t.id; });
      if (reaches(t.id, n.id)) { state($('pl-state'), 'error', 'That wire would make a loop; a plan runs forward only.'); drawWires(); return; }
      wires.push({ from: n.id, port: port, to: t.id });
      drawWires(); markDirty();
    }
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  }

  function reaches(fromId, toId) {
    var seen = {}, stack = [fromId];
    while (stack.length) {
      var id = stack.pop(); if (id === toId) return true;
      if (seen[id]) continue; seen[id] = true;
      wires.forEach(function (w) { if (w.from === id) stack.push(w.to); });
    }
    return false;
  }

  function portXY(n, port) {
    if (port === 'in') return { x: n.x, y: n.y + 17 };
    var i = portsOf(n.op).indexOf(port);
    return { x: n.x + n.el.offsetWidth, y: n.y + 17 + Math.max(0, i) * 22 };
  }
  function curve(a, b) {
    var dx = Math.max(40, Math.abs(b.x - a.x) / 2);
    return 'M' + a.x + ',' + a.y + ' C' + (a.x + dx) + ',' + a.y + ' ' + (b.x - dx) + ',' + b.y + ' ' + b.x + ',' + b.y;
  }

  function drawWires() {
    var svg = $('wires'); if (!svg) return;
    svg.innerHTML = '';
    var w = 0, h = 0;
    nodes.forEach(function (n) { w = Math.max(w, n.x + 400); h = Math.max(h, n.y + 300); });
    svg.setAttribute('width', w); svg.setAttribute('height', h);
    $('nodes').style.width = w + 'px'; $('nodes').style.height = h + 'px';
    wires.forEach(function (wi) {
      var a = nodes.find(function (n) { return n.id === wi.from; }), b = nodes.find(function (n) { return n.id === wi.to; });
      if (!a || !b) return;
      var path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', curve(portXY(a, wi.port), portXY(b, 'in')));
      var t = document.createElementNS('http://www.w3.org/2000/svg', 'title');
      t.textContent = a.op + ' (' + wi.port + ') → ' + b.op + '. Click to remove.';
      path.appendChild(t);
      path.addEventListener('click', function () { wires = wires.filter(function (x) { return x !== wi; }); drawWires(); markDirty(); });
      svg.appendChild(path);
    });
  }

  // ── compiling the canvas to IAC's plan format ──────────────────────────
  // A chain follows `next`; a nested port (steps/then/else) compiles its own
  // chain into that argument. Several steps with no incoming wire are run
  // top to bottom, and the Plan tab shows exactly what that makes.
  function chain(startId, seen, order, top) {
    var out = [], id = startId;
    while (id != null && !seen[id]) {
      seen[id] = true;
      var n = nodes.find(function (m) { return m.id === id; }); if (!n) break;
      order.push(n); if (top) top.push(n);
      var args = JSON.parse(JSON.stringify(n.args || {}));
      portsOf(n.op).forEach(function (p) {
        if (p === 'next') return;
        var w = wires.find(function (x) { return x.from === n.id && x.port === p; });
        args[p] = w ? chain(w.to, seen, order, null) : [];
      });
      var step = {};
      n.order.forEach(function (k) {
        if (k === 'op') step.op = n.op; else if (k === 'args') step.args = args;
        else if (k in n.extra) step[k] = n.extra[k];
      });
      Object.keys(n.extra).forEach(function (k) { if (!(k in step)) step[k] = n.extra[k]; });
      out.push(step);
      var nx = wires.find(function (x) { return x.from === n.id && x.port === 'next'; });
      id = nx ? nx.to : null;
    }
    return out;
  }

  var lastTop = [];
  function compile() {
    var incoming = {}; wires.forEach(function (w) { incoming[w.to] = true; });
    var roots = nodes.filter(function (n) { return !incoming[n.id]; })
      .sort(function (a, b) { return a.y - b.y || a.x - b.x; });
    var seen = {}, plan = [], order = [], top = [];
    roots.forEach(function (r) { plan = plan.concat(chain(r.id, seen, order, top)); });
    lastTop = top;
    var env = JSON.parse(JSON.stringify(doc.envelope || {}));
    try { env.data_payload = JSON.parse($('pl-payload').value || '{}'); } catch (e) { env.data_payload = env.data_payload || {}; }
    try { env.config = JSON.parse($('pl-config').value || '{}'); } catch (e) { env.config = env.config || {}; }
    env.plan = plan;
    env._gui_layout = {
      // in plan order, parent before its nested steps, so a load can match
      // each position to its step without guessing
      nodes: order.map(function (n) { return { id: n.id, op: n.op, x: Math.round(n.x), y: Math.round(n.y) }; }),
      wires: wires.map(function (w) { return { from: w.from, port: w.port, to: w.to }; })
    };
    return env;
  }

  // ── loading a pipeline onto the canvas ─────────────────────────────────
  function clearCanvas() {
    nodes.forEach(function (n) { n.el.remove(); });
    nodes = []; wires = []; selected = null; nextId = 1;
    $('canvas-empty').hidden = false;
    renderStepPane(); drawWires();
  }

  // Steps laid out in a row; a nested list hangs below its step. Every step
  // is drawn, including one whose operation this host lacks.
  function layout(steps, x, y, fromId, port) {
    var prev = fromId, prevPort = port, cx = x;
    (steps || []).forEach(function (step) {
      if (!step || typeof step !== 'object' || !step.op) return;
      var args = JSON.parse(JSON.stringify(step.args || {}));
      var nested = {};
      (opSchema(step.op) ? opSchema(step.op).ports || [] : []).forEach(function (p) {
        if (Array.isArray(args[p])) { nested[p] = args[p]; delete args[p]; }
      });
      var n = makeNode(step.op, args, cx, y, null, stepParts(step));
      if (prev != null) wires.push({ from: prev, port: prevPort, to: n.id });
      var dy = 170;
      Object.keys(nested).forEach(function (p) {
        if (nested[p].length) { layout(nested[p], cx + 40, y + dy, n.id, p); dy += 170; }
      });
      prev = n.id; prevPort = 'next'; cx += 260;
    });
  }

  function loadPipeline(name, data, stamp) {
    clearCanvas();
    var env = JSON.parse(JSON.stringify(data || {}));
    var plan = Array.isArray(env.plan) ? env.plan : [];
    var gui = env._gui_layout; delete env.plan; delete env._gui_layout;
    $('pl-payload').value = pretty(env.data_payload || {});
    $('pl-config').value = pretty(env.config || {});
    delete env.data_payload; delete env.config;
    doc = { name: name || '', stamp: stamp || null, envelope: env };
    // A saved layout is used only if it still matches the plan step for
    // step; otherwise the plan (the thing that runs) wins and is laid out.
    var flat = []; (function walk(s) { (s || []).forEach(function (st) {
      if (!st || !st.op) return; flat.push(st);
      NESTED.forEach(function (k) { if (st.args && Array.isArray(st.args[k])) walk(st.args[k]); }); }); })(plan);
    var fits = gui && Array.isArray(gui.nodes) && Array.isArray(gui.wires) && gui.nodes.length === flat.length &&
      gui.nodes.every(function (g, i) { return g && g.op === flat[i].op; });
    if (fits) {
      var byId = {};
      gui.nodes.forEach(function (g, i) { byId[g.id] = flat[i]; });
      gui.nodes.forEach(function (g) {
        var st = byId[g.id]; var args = JSON.parse(JSON.stringify(st.args || {}));
        (opSchema(st.op) ? opSchema(st.op).ports || [] : []).forEach(function (p) { delete args[p]; });
        makeNode(st.op, args, g.x, g.y, g.id, stepParts(st));
      });
      wires = gui.wires.filter(function (w) { return byId[w.from] && byId[w.to]; });
      // the plan is what runs: if the saved drawing does not compile back to
      // it exactly, the drawing is dropped and the plan is laid out instead
      if (JSON.stringify(compile().plan) !== JSON.stringify(plan)) { clearCanvas(); fits = false; }
    }
    if (!fits) layout(plan, 40, 40, null, null);
    $('pl-name').textContent = name || 'unsaved';
    $('pl-pick').value = name || '';
    drawWires(); markDirty(false);
    var missing = nodes.filter(function (n) { return !opSchema(n.op); }).length;
    state($('pl-state'), missing ? 'warn' : 'ok', plan.length + ' steps' + (missing ? ', ' + missing + ' not on this host' : ''));
  }

  function refreshPipelineList() {
    return api('/api/pipelines').then(function (d) {
      var pick = $('pl-pick'); var keep = pick.value;
      pick.innerHTML = '<option value="">Open a pipeline…</option>';
      d.pipelines.forEach(function (p) {
        var o = new Option(p.name + (p.problem ? ' (not a pipeline)' : ' · ' + p.steps + ' steps'), p.name);
        o.disabled = !!p.problem; o.title = p.problem || p.about || '';
        pick.appendChild(o);
      });
      pick.value = keep;
    });
  }

  function openPipeline(name) {
    if (!name) return;
    if (dirty && !confirm('The canvas has changes that are not saved. Open ' + name + ' anyway?')) { $('pl-pick').value = doc.name; return; }
    api('/api/pipeline?name=' + encodeURIComponent(name)).then(function (d) {
      loadPipeline(d.name, d.pipeline, d.stamp);
    }).catch(function (e) { state($('pl-state'), 'error', e.message); });
  }

  function save(asName) {
    var name = asName || doc.name;
    if (!name) {
      name = prompt('Save the pipeline as (a name ending in .json):', 'my_pipeline.json');
      if (!name) return;
      if (!/\.json$/.test(name)) name += '.json';
    }
    var overwrite = !asName && name === doc.name && doc.stamp != null;
    api('/api/pipeline/save', { name: name, pipeline: compile(), overwrite: overwrite, base_stamp: overwrite ? doc.stamp : null })
      .then(function (d) {
        doc.name = d.name; doc.stamp = d.stamp; $('pl-name').textContent = d.name;
        markDirty(false); state($('pl-state'), 'ok', 'saved ' + d.name);
        return refreshPipelineList().then(function () { $('pl-pick').value = d.name; });
      }).catch(function (e) { state($('pl-state'), 'error', e.message); });
  }

  function validateNow() {
    return api('/api/validate', { pipeline: compile() }).then(function (d) {
      if (d.valid) state($('pl-state'), 'ok', 'valid: ready to run');
      else state($('pl-state'), 'error', d.errors.length + ' problem(s): ' + d.errors[0]);
      return d;
    }).catch(function (e) { state($('pl-state'), 'error', e.message); });
  }

  function runNow() {
    nodes.forEach(function (n) { n.el.classList.remove('is-ok', 'is-failed'); });
    var out = $('run-out'); out.innerHTML = '<p class="ib-hint">Running…</p>'; showTab('run');
    state($('pl-state'), 'warn', 'running');
    api('/api/run', { pipeline: compile() }).then(function (d) {
      out.innerHTML = '';
      if (d.status === 'refused') {
        state($('pl-state'), 'error', 'not run: ' + (d.errors || [])[0]);
        var box = el('div', 'ib-result is-failed', '<header><strong>Not run</strong></header>');
        var ul = el('ul', 'ib-problems'); (d.errors || []).forEach(function (x) { ul.appendChild(el('li', '', esc(x))); });
        box.appendChild(ul); out.appendChild(box); return;
      }
      var hist = d.history || [], bad = 0;
      hist.forEach(function (h, i) {
        var f = failed(h.data) || failed(h);
        if (f) bad++;
        out.appendChild(resultBlock((i + 1) + '. ' + (h.op || 'step'), h.data !== undefined ? h.data : h,
          h.elapsed != null ? h.elapsed + 's' : ''));
      });
      // Light up the top-level steps in order; nested steps are in the list.
      var top = lastTop;
      hist.forEach(function (h, i) { if (top[i] && top[i].op === h.op) top[i].el.classList.add(failed(h.data) || failed(h) ? 'is-failed' : 'is-ok'); });
      if (d.error) out.insertBefore(errorBlock('The run stopped', d.error), out.firstChild);
      out.appendChild(el('details', '', '<summary>Payload at the end</summary><pre class="ib-code ib-pre">' + esc(pretty(d.final_payload)) + '</pre>'));
      var msg = hist.length + ' step(s) in ' + d.seconds + 's' + (bad ? ', ' + bad + ' failed' : '');
      state($('pl-state'), d.error || bad ? 'error' : 'ok', d.error ? 'stopped: ' + d.error : msg);
    }).catch(function (e) { out.innerHTML = ''; out.appendChild(errorBlock('The run could not start', e)); state($('pl-state'), 'error', e.message); });
  }
  function exportFile() {
    var data = compile();
    var blob = new Blob([JSON.stringify(data, null, 2) + '\n'], { type: 'application/json' });
    var a = el('a'); a.href = URL.createObjectURL(blob); a.download = doc.name || 'pipeline.json';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  }

  function importFile(file) {
    var reader = new FileReader();
    reader.onload = function () {
      try {
        var data = JSON.parse(reader.result);
        if (!data || !Array.isArray(data.plan)) throw new Error('no "plan" list: this is not a pipeline');
        loadPipeline('', data, null); markDirty();
        state($('pl-state'), 'ok', 'imported ' + file.name + '; Save to keep it in IAC/pipelines');
      } catch (e) { state($('pl-state'), 'error', file.name + ': ' + e.message); }
    };
    reader.readAsText(file);
  }

  // the canvas as it was, across a reload
  function saveDraft() {
    try {
      localStorage.setItem('iac-builder.draft', JSON.stringify({ name: doc.name, stamp: doc.stamp, dirty: dirty, pipeline: compile() }));
    } catch (e) {}
  }
  function restoreDraft() {
    try {
      var d = JSON.parse(localStorage.getItem('iac-builder.draft') || 'null');
      if (d && d.pipeline && Array.isArray(d.pipeline.plan) && d.pipeline.plan.length) {
        loadPipeline(d.name, d.pipeline, d.stamp); markDirty(!!d.dirty);
      }
    } catch (e) {}
  }

  // ════════════════════════════════════════════════════════════════════
  // IAC APPS (through apps.*)
  // ════════════════════════════════════════════════════════════════════
  var appsLoaded = false;

  function call(op, args) { return api('/api/call', { op: op, args: args || {} }); }

  function appsOut(title, d) {
    var out = $('apps-out'); out.innerHTML = '';
    out.appendChild(resultBlock(title, d.result, d.seconds != null ? d.seconds + 's' : ''));
  }

  function loadApps() {
    appsLoaded = true;
    var list = $('apps-list'); list.innerHTML = '<p class="ib-hint">Reading the apps…</p>';
    Promise.all([call('apps.list', { deep: $('apps-deep').checked }), call('apps.status')]).then(function (r) {
      var apps = (((r[0].result || {}).data) || {}).apps || [];
      var running = ((((r[1].result || {}).data) || {}).running) || [];
      list.innerHTML = '';
      if (!apps.length) { list.appendChild(el('p', 'ib-hint', 'No IAC Apps were found under the launcher\'s roots.')); return; }
      apps.forEach(function (a) { list.appendChild(appCard(a, running)); });
    }).catch(function (e) { list.innerHTML = ''; list.appendChild(errorBlock('apps.list failed', e)); });
  }

  function appCard(a, running) {
    var card = el('div', 'dss-card ib-app');
    var mine = running.filter(function (r) { return (r.app || r.name) === a.name; });
    var ready = a.ready === undefined ? null : !!a.ready;
    card.innerHTML = '<div class="ib-app-head"><strong>' + esc(a.title || a.name) + '</strong><code>' + esc(a.name) +
      ' v' + esc(a.version || '?') + '</code>' +
      (mine.length ? '<span class="dss-status"><span class="dss-dot"></span> running</span>' : '') +
      (ready === false ? '<span class="dss-status"><span class="dss-dot dss-dot--warning"></span> needs setup</span>' : '') +
      '</div><p>' + esc(a.summary || '') + '</p>';
    var row = el('div', 'ib-row');
    var cmds = a.commands || [];
    var pick = el('select', 'dss-select'); cmds.forEach(function (c) { pick.appendChild(new Option(c, c)); });
    if (a.services && a.services.length) pick.value = a.services[0];
    if (cmds.length) row.appendChild(pick);
    [['Run', function () { return call('apps.run', { app: a.name, command: pick.value }); }],
     ['Stop', function () { return call('apps.stop', { app: a.name }); }],
     ['Check', function () { return call('apps.check', { app: a.name }); }],
     ['Export', function () { return call('apps.export', { app: a.name }); }]].forEach(function (b) {
      var btn = el('button', 'dss-button dss-button--secondary dss-button--sm', b[0]); btn.type = 'button';
      btn.addEventListener('click', function () {
        btn.disabled = true;
        b[1]().then(function (d) { appsOut('apps.' + b[0].toLowerCase() + ' ' + a.name, d); if (b[0] === 'Run' || b[0] === 'Stop') loadApps(); })
          .catch(function (e) { $('apps-out').innerHTML = ''; $('apps-out').appendChild(errorBlock(b[0] + ' ' + a.name, e)); })
          .then(function () { btn.disabled = false; });
      });
      row.appendChild(btn);
    });
    var ui = mine.map(function (r) { return r.url; }).filter(Boolean)[0];
    if (ui) { var link = el('a', 'dss-button dss-button--sm', 'Open'); link.href = ui; link.target = '_blank'; link.rel = 'noopener'; row.appendChild(link); }
    card.appendChild(row);
    return card;
  }

  function renderNewAppForm() {
    var form = $('apps-new'); var s = OPS['apps.new'];
    if (!s) { form.innerHTML = '<p class="ib-hint">This host has no apps.new operation.</p>'; return; }
    schemaForm(form, s.parameters, { kind: 'ui' });
    var go = el('button', 'dss-button dss-button--sm', 'Create the app'); go.type = 'submit'; form.appendChild(go);
    form.onsubmit = function (ev) {
      ev.preventDefault();
      var got = formValues(form);
      if (got.errors.length) { $('apps-out').innerHTML = ''; $('apps-out').appendChild(errorBlock('Not created', got.errors.join('; '))); return; }
      go.disabled = true;
      call('apps.new', got.values).then(function (d) { appsOut('apps.new', d); loadApps(); })
        .catch(function (e) { $('apps-out').innerHTML = ''; $('apps-out').appendChild(errorBlock('apps.new', e)); })
        .then(function () { go.disabled = false; });
    };
  }

  // ════════════════════════════════════════════════════════════════════
  // AGENTS (DNLAAS's own validator and writer)
  // ════════════════════════════════════════════════════════════════════
  var agentsChecked = false;

  function agentsStatus() {
    agentsChecked = true;
    api('/api/agents/status').then(function (d) {
      $('ag-status').textContent = d.available
        ? 'DNLAAS is here: specs (' + d.spec_version + ') are checked by its own validator, against this host\'s live operations, and saved only through its own writer.'
        : d.why;
      ['ag-check', 'ag-save', 'ag-list'].forEach(function (id) { $(id).disabled = !d.available; });
    });
    try { $('ag-host').value = localStorage.getItem('iac-builder.host') || ''; } catch (e) {}
  }

  function agentSpec() {
    try { return { spec: JSON.parse($('ag-spec').value || 'null') }; }
    catch (e) { return { error: 'The spec is not valid JSON: ' + e.message }; }
  }

  function agentVerdict(d) {
    var out = $('ag-out'); out.innerHTML = '';
    if (d.ok) {
      out.appendChild(el('div', 'ib-result is-ok', '<header><strong>No problems</strong><em>this spec runs in every mode it declares</em></header>'));
      if (d.resolved) out.appendChild(el('details', '', '<summary>The spec as it resolves (presets applied)</summary><pre class="ib-code ib-pre">' + esc(pretty(d.resolved)) + '</pre>'));
      return;
    }
    var box = el('div', 'ib-result is-failed', '<header><strong>' + d.problems.length + ' problem(s)</strong></header>');
    var ul = el('ul', 'ib-problems');
    d.problems.forEach(function (p) { ul.appendChild(el('li', '', '<code>' + esc(p.field) + '</code> ' + esc(p.message))); });
    box.appendChild(ul); out.appendChild(box);
  }

  function rememberHost() { try { localStorage.setItem('iac-builder.host', $('ag-host').value.trim()); } catch (e) {} }

  // ════════════════════════════════════════════════════════════════════
  // OPERATIONS: call any one
  // ════════════════════════════════════════════════════════════════════
  function fillCallOps() {
    var dl = $('call-ops'); dl.innerHTML = '';
    OPLIST.forEach(function (o) { dl.appendChild(new Option(o.op)); });
  }
  function renderCallForm() {
    var s = OPS[$('call-op').value.trim()];
    $('call-desc').textContent = s ? (s.description || '') + (s.readonly ? ' (changes nothing)' : '') : '';
    if (s) schemaForm($('call-form'), s.parameters, {}); else $('call-form').innerHTML = '';
  }

  // A pipeline becomes an IAC App of kind pipeline through apps.new itself:
  // the same operation the Apps view, the CLI and any agent use.
  function saveAsApp() {
    var env = compile();
    var base = (doc.name || 'my_pipeline').replace(/\.json$/, '').toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^[^a-z]+/, '');
    var name = prompt('App name (lowercase letters, digits, - or _, starting with a letter):', base || 'my-pipeline');
    if (!name) return;
    var summary = prompt('One sentence on what this pipeline does:', typeof env._doc === 'string' ? env._doc : '');
    if (summary === null) return;
    state($('pl-state'), 'warn', 'making the IAC App…');
    call('apps.new', { name: name.trim(), kind: 'pipeline', summary: summary.trim() || undefined, pipeline: env }).then(function (d) {
      if (failed(d.result)) { state($('pl-state'), 'error', d.result.error || 'apps.new failed'); return; }
      appsLoaded = false;
      state($('pl-state'), 'ok', 'IAC App ' + d.result.data.app + ' made at ' + d.result.data.path);
    }).catch(function (e) { state($('pl-state'), 'error', e.message); });
  }

  // ── wiring ────────────────────────────────────────────────────────────
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('.ib-mode').forEach(function (b) { b.addEventListener('click', function () { showView(b.dataset.view); }); });
    document.querySelectorAll('.ib-tab').forEach(function (b) { b.addEventListener('click', function () { showTab(b.dataset.tab); }); });

    $('op-search').addEventListener('input', function (e) { renderOpList(e.target.value); });
    $('pl-pick').addEventListener('change', function (e) { openPipeline(e.target.value); });
    $('pl-new').addEventListener('click', function () {
      if (dirty && !confirm('Start a new pipeline? The canvas has changes that are not saved.')) return;
      loadPipeline('', NEW_PIPELINE(), null); state($('pl-state'), '', '');
    });
    $('pl-import').addEventListener('click', function () { $('pl-file').click(); });
    $('pl-file').addEventListener('change', function (e) { if (e.target.files[0]) importFile(e.target.files[0]); e.target.value = ''; });
    $('pl-export').addEventListener('click', exportFile);
    $('pl-save').addEventListener('click', function () { save(); });
    $('pl-saveas').addEventListener('click', function () {
      var n = prompt('Save a copy as (a name ending in .json):', doc.name || 'my_pipeline.json');
      if (n) save(/\.json$/.test(n) ? n : n + '.json');
    });
    $('pl-asapp').addEventListener('click', saveAsApp);
    $('pl-validate').addEventListener('click', validateNow);
    $('pl-run').addEventListener('click', runNow);
    $('pl-payload').addEventListener('change', function () { markDirty(); });
    $('pl-config').addEventListener('change', function () { markDirty(); });
    $('canvas').addEventListener('keydown', function (e) {
      if ((e.key === 'Delete' || e.key === 'Backspace') && selected && document.activeElement === $('canvas')) { removeNode(selected); }
    });
    $('canvas').addEventListener('pointerdown', function (e) { if (e.target === $('canvas') || e.target === $('nodes')) select(null); });
    window.addEventListener('beforeunload', function (e) { if (dirty) { saveDraft(); } });

    $('apps-refresh').addEventListener('click', loadApps);
    $('apps-deep').addEventListener('change', loadApps);

    $('ag-list').addEventListener('click', function () {
      rememberHost();
      var box = $('ag-agents'); box.innerHTML = '';
      api('/api/agents?host=' + encodeURIComponent($('ag-host').value.trim())).then(function (d) {
        if (!d.agents.length) { box.appendChild(el('p', 'ib-hint', 'No agent specs in that host yet.')); return; }
        d.agents.forEach(function (a) {
          var b = el('button', '', esc(a.key) + (a.title ? ' · ' + esc(a.title) : '')); b.type = 'button';
          b.addEventListener('click', function () {
            api('/api/agent?host=' + encodeURIComponent($('ag-host').value.trim()) + '&key=' + encodeURIComponent(a.key))
              .then(function (x) { $('ag-spec').value = pretty(x.spec); $('ag-out').innerHTML = ''; })
              .catch(function (e) { $('ag-out').innerHTML = ''; $('ag-out').appendChild(errorBlock('Could not open ' + a.key, e)); });
          });
          box.appendChild(b);
        });
      }).catch(function (e) { box.appendChild(errorBlock('Could not list agents', e)); });
    });
    $('ag-check').addEventListener('click', function () {
      var s = agentSpec(); rememberHost();
      if (s.error) { $('ag-out').innerHTML = ''; $('ag-out').appendChild(errorBlock('Not checked', s.error)); return; }
      api('/api/agent/check', { spec: s.spec, host: $('ag-host').value.trim() || null }).then(agentVerdict)
        .catch(function (e) { $('ag-out').innerHTML = ''; $('ag-out').appendChild(errorBlock('Not checked', e)); });
    });
    $('ag-save').addEventListener('click', function () {
      var s = agentSpec(); rememberHost();
      if (s.error) { $('ag-out').innerHTML = ''; $('ag-out').appendChild(errorBlock('Not saved', s.error)); return; }
      api('/api/agent/save', { spec: s.spec, host: $('ag-host').value.trim(), overwrite: $('ag-overwrite').checked })
        .then(function (d) { $('ag-out').innerHTML = ''; $('ag-out').appendChild(el('div', 'ib-result is-ok', '<header><strong>Saved</strong><em>' + esc(d.path) + '</em></header>')); })
        .catch(function (e) { $('ag-out').innerHTML = ''; $('ag-out').appendChild(errorBlock('Not saved', e)); });
    });

    $('call-op').addEventListener('input', renderCallForm);
    $('call-go').addEventListener('click', function () {
      var op = $('call-op').value.trim(); var got = formValues($('call-form'));
      var out = $('call-out'); out.innerHTML = '';
      if (got.errors.length) { out.appendChild(errorBlock('Not called', got.errors.join('; '))); return; }
      $('call-go').disabled = true;
      call(op, got.values).then(function (d) { out.appendChild(resultBlock(op, d.result, d.seconds + 's')); })
        .catch(function (e) { out.appendChild(errorBlock(op, e)); })
        .then(function () { $('call-go').disabled = false; });
    });

    loadRegistry().then(function () {
      refreshPipelineList(); restoreDraft();
      var v = 'pipelines'; try { v = localStorage.getItem('iac-builder.view') || v; } catch (e) {}
      showView(v);
    });
  });
})();
