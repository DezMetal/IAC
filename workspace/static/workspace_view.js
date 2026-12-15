/*
 * workspace_view.js -- THE workspace view: one file, every host.
 *
 * Owned beside IAC workspace/service.py, which owns what it shows. Aether's
 * /workspace and the Dash's Workspace page both MOUNT this and keep no copy;
 * the routes are the service's own blueprint, so the view works
 * whichever host is running.
 *
 *   WorkspaceView.mount(element, { api, toast, confirm, sections }) -> { refresh(), stop() }
 *
 * Review as collaboration (operator, 2026-11-19):
 *   * a summary bar first: what is waiting, Approve all / Reject all;
 *   * access requests, only when there are any;
 *   * pending changes grouped by the run that made them, DIFF OPEN, unified
 *     or side by side;
 *   * TWEAK: edit a staged change before approving; it stays the proposer's
 *     change, marked as adjusted (stage.py keeps that);
 *   * folders and kept versions folded until wanted, remembered.
 * `sections` picks from 'requests', 'pending', 'roots', 'kept' (default all).
 * Nothing asks on a timer: /api/changes?source=workspace says WHEN.
 */
(function () {
  'use strict';

  var OPEN_FIRST = 3;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function defaultApi(path, body) {
    var opts = { headers: { 'Accept': 'application/json' } };
    if (body !== undefined) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (d) {
        if (!r.ok) throw new Error((d && (d.message || d.error)) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function when(t) { return t ? new Date(t * 1000).toLocaleString() : ''; }
  function tag(text, tone) {
    var dot = tone ? '<span class="dss-dot dss-dot--' + tone + '"></span> ' : '';
    return '<span class="dss-tag">' + dot + esc(text) + '</span>';
  }
  function remembered(key, dflt) {
    try { var v = localStorage.getItem('wv.' + key); return v === null ? dflt : v === '1'; } catch (e) { return dflt; }
  }
  function remember(key, on) { try { localStorage.setItem('wv.' + key, on ? '1' : '0'); } catch (e) {} }

  function sideBySide(lines) {
    var rows = [], dels = [], adds = [];
    function flush() {
      var n = Math.max(dels.length, adds.length);
      for (var i = 0; i < n; i++) rows.push([dels[i], adds[i]]);
      dels = []; adds = [];
    }
    lines.forEach(function (l) {
      if (l.indexOf('---') === 0 || l.indexOf('+++') === 0) return;
      var c = l.charAt(0);
      if (c === '-') dels.push(l.slice(1));
      else if (c === '+') adds.push(l.slice(1));
      else { flush(); rows.push(c === '@' ? ['@', l] : [l.slice(1), l.slice(1)]); }
    });
    flush();
    return '<div class="wv-sbs" tabindex="0">' + rows.map(function (r) {
      if (r[0] === '@') return '<div class="wv-sbs-row wv-hunk"><span class="wv-sbs-cell wv-sbs-wide">' + esc(r[1]) + '</span></div>';
      var L = r[0], R = r[1], same = L === R;
      return '<div class="wv-sbs-row"><span class="wv-sbs-cell' + (same ? '' : (L === undefined ? ' wv-blank' : ' wv-del')) + '">' + esc(L === undefined ? '' : L) + '</span>' +
        '<span class="wv-sbs-cell' + (same ? '' : (R === undefined ? ' wv-blank' : ' wv-add')) + '">' + esc(R === undefined ? '' : R) + '</span></div>';
    }).join('') + '</div>';
  }
  function unified(lines) {
    return '<pre class="wv-diff" tabindex="0">' + lines.map(function (l) {
      var c = (l.indexOf('+++') === 0 || l.indexOf('---') === 0) ? 'wv-meta' : l.charAt(0) === '@' ? 'wv-hunk' :
        l.charAt(0) === '+' ? 'wv-add' : l.charAt(0) === '-' ? 'wv-del' : '';
      return '<span class="wv-l ' + c + '">' + esc(l || ' ') + '</span>';
    }).join('') + '</pre>';
  }

  function mount(root, opts) {
    opts = opts || {};
    var api = opts.api || defaultApi;
    var toast = opts.toast || function (m) { if (window.console) console.log(m); };
    var ask = opts.confirm || function (m) { return window.confirm(m); };
    var want = opts.sections || ['requests', 'pending', 'roots', 'kept'];
    var alive = true, es = null, timer = null, note = null;
    var open = {}, closed = {}, editing = {}, mode = remembered('sbs', false) ? 'sbs' : 'unified';
    var counts = { pending: 0, requests: 0, roots: 0 };
    root.classList.add('wv-root');

    function fold(key, title, lead, body) {
      var on = remembered('open.' + key, false);
      return '<details class="wv-section"' + (on ? ' open' : '') + ' data-wv-fold="' + key + '">' +
        '<summary class="wv-section-head"><span class="wv-h2">' + title + '</span><span class="wv-count" data-wv-count="' + key + '"></span></summary>' +
        '<p class="wv-lead">' + lead + '</p>' + body + '</details>';
    }

    root.innerHTML = '<div class="wv-summary" data-wv-summary></div>' + want.map(function (k) {
      if (k === 'requests') return '<div class="wv-requests" data-wv-requests></div>';
      if (k === 'pending') return '<section class="wv-pending" aria-label="Changes waiting"><div data-wv-pending></div></section>';
      if (k === 'roots') return fold('roots', 'Where agents may work',
        '<strong>Every folder listed is shown to agents in full.</strong> Anything outside is refused with a reason. A change here is live at once and saved.',
        '<div class="wv-tablewrap"><table class="wv-table"><thead><tr><th>Folder</th><th>Access</th><th>Edits</th><th><span class="wv-sr">Remove</span></th></tr></thead><tbody data-wv-roots></tbody></table></div>' +
        '<form class="wv-addroot" data-wv-addroot><input class="dss-input" name="path" required placeholder="A folder to allow, e.g. C:\\Users\\you\\Projects\\thing" aria-label="Folder path">' +
        '<select class="dss-select" name="access" aria-label="Access"><option value="write">Read and write</option><option value="read">Read only</option></select>' +
        '<select class="dss-select" name="staging" aria-label="Edits"><option value="true">Edits need approval</option><option value="false">Write directly, keep a copy</option></select>' +
        '<button class="dss-button dss-button--sm" type="submit">Allow</button></form>');
      if (k === 'kept') return fold('kept', 'Kept versions',
        '<strong>Every overwrite keeps the version it replaced.</strong> Restoring is itself a write: on a reviewed folder it waits above for approval.',
        '<div data-wv-kept></div>');
      return '';
    }).join('');
    var pend = root.querySelector('[data-wv-pending]') || document.createElement('div');

    function say(msg) {
      if (!note && root.parentNode) {
        note = document.createElement('p');
        note.className = 'wv-soft';
        note.setAttribute('role', 'status');
        root.parentNode.insertBefore(note, root);
      }
      if (note) { note.textContent = msg || ''; note.hidden = !msg; }
    }
    function listen() {
      if (!window.EventSource) { say('This browser cannot receive live updates; reload to see changes.'); return; }
      var seen = false;
      es = new EventSource('/api/changes?source=workspace');
      es.addEventListener('ready', function () { say(''); if (seen) refresh(); seen = true; });
      es.addEventListener('changed', function () { if (!alive || !root.isConnected) return stop(); refresh(); });
      es.addEventListener('degraded', function (e) {
        var m = ''; try { m = JSON.parse(e.data).message; } catch (x) { m = ''; }
        say(m || 'Live updates are off; reload the page to see changes.');
        es.close();
      });
      es.onerror = function () { say('Live updates paused, reconnecting…'); };
    }
    function stop() {
      alive = false;
      if (es) { es.close(); es = null; }
      if (timer) clearTimeout(timer);
      if (note && note.parentNode) note.parentNode.removeChild(note);
    }
    function refresh() {
      if (timer) return;
      timer = setTimeout(function () { timer = null; load(); }, 150);
    }

    function summary() {
      var box = root.querySelector('[data-wv-summary]'); if (!box) return;
      var n = counts.pending, q = counts.requests, bits = [];
      if (n) bits.push('<strong>' + n + ' change' + (n === 1 ? '' : 's') + ' waiting</strong>');   // none: the note below says so
      if (q) bits.push('<strong>' + q + ' access request' + (q === 1 ? '' : 's') + '</strong>');
      if (counts.roots) bits.push(counts.roots + ' folder' + (counts.roots === 1 ? '' : 's') + ' open to agents');
      box.innerHTML = '<p class="wv-summary-text">' + bits.join(' · ') + '</p>' +
        (n ? '<div class="wv-actions"><button type="button" class="dss-button dss-button--sm" data-wv-all-ok>Approve all</button>' +
          '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-all-no>Reject all</button>' +
          '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-mode aria-pressed="' + (mode === 'sbs') + '">' +
          (mode === 'sbs' ? 'Unified diffs' : 'Side by side') + '</button></div>' : '');
      var rc = root.querySelector('[data-wv-count="roots"]'); if (rc) rc.textContent = counts.roots ? String(counts.roots) : '';
    }

    function load() {
      loadRequests();
      loadRoots();
      var kept = root.querySelector('[data-wv-fold="kept"]');
      if (kept && kept.open) loadKept();
      if (!root.querySelector('[data-wv-pending]')) { summary(); return Promise.resolve(); }
      return api('/api/workspace/pending?by=run').then(function (d) {
        if (!alive) return;
        counts.pending = ((d && d.pending) || []).length;
        draw(d || {});
        summary();
      }).catch(function (e) {
        pend.innerHTML = '<p class="wv-bar-note">Could not read the pending changes: ' + esc(e.message) + '</p>';
      });
    }
    function act(kind, body, okWords) {
      return api('/api/workspace/' + kind, body).then(function (d) {
        var skipped = (d && d.skipped) || [];
        toast(skipped.length ? (okWords + ' — ' + skipped.length + ' skipped (' + skipped[0].reason + ')') : okWords);
      }).catch(function (e) { toast(e.message || 'That did not work.'); }).then(load);
    }

    function loadRequests() {
      var box = root.querySelector('[data-wv-requests]'); if (!box) return;
      api('/api/workspace/access').then(function (d) {
        var reqs = (d && d.requests) || [];
        counts.requests = reqs.length; summary();
        box.innerHTML = reqs.map(function (q) {
          return '<div class="wv-ask" data-wv-req="' + esc(q.id) + '">' +
            '<p class="wv-line"><strong>' + esc(q.requested_by) + ' asks to work in a folder.</strong> ' + (q.reason ? esc(q.reason) : '') + '</p>' +
            '<p class="wv-path">' + esc(q.path) + (q.exists ? '' : '  (will be created)') + '</p>' +
            '<div class="wv-actions"><select class="dss-select" data-wv-acc aria-label="Access"><option value="write">Read and write</option><option value="read">Read only</option></select>' +
            '<select class="dss-select" data-wv-stg aria-label="Edits"><option value="true">Edits need approval</option><option value="false">Write directly</option></select>' +
            '<button type="button" class="dss-button dss-button--sm" data-wv-grant>Allow</button>' +
            '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-deny>Not now</button></div></div>';
        }).join('');
      }).catch(function () { box.innerHTML = ''; });
    }

    function loadRoots() {
      var body = root.querySelector('[data-wv-roots]'); if (!body) return;
      api('/api/workspace/roots').then(function (d) {
        var roots = (d && d.roots) || [];
        counts.roots = roots.length; summary();
        body.innerHTML = roots.length ? roots.map(function (r) {
          return '<tr data-wv-root="' + esc(r.name) + '"><td class="wv-folder"><strong>' + esc(r.name) + '</strong>' + (r.default ? ' ' + tag('default') : '') +
            '<span class="wv-path wv-sub' + (r.exists ? '' : ' wv-missing') + '"' + (r.exists ? '' : ' title="This folder does not exist right now"') + '>' + esc(r.path) + '</span></td>' +
            '<td><select class="dss-select" data-wv-root-access aria-label="Access for ' + esc(r.name) + '"><option value="write"' + (r.access === 'write' ? ' selected' : '') + '>Read and write</option>' +
            '<option value="read"' + (r.access === 'read' ? ' selected' : '') + '>Read only</option></select></td>' +
            '<td><select class="dss-select" data-wv-root-staging aria-label="Edits in ' + esc(r.name) + '"><option value="true"' + (r.staging ? ' selected' : '') + '>Need approval</option>' +
            '<option value="false"' + (r.staging ? '' : ' selected') + '>Write directly</option></select>' + (r.pending ? ' ' + tag(r.pending + ' waiting', 'warning') : '') + '</td>' +
            '<td><button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-root-remove>Remove</button></td></tr>';
        }).join('') : '<tr><td colspan="4" class="wv-soft">No folders yet. Add one, or agents have nowhere to work.</td></tr>';
      }).catch(function (e) { body.innerHTML = '<tr><td colspan="4" class="wv-soft">' + esc(e.message) + '</td></tr>'; });
    }

    function loadKept() {
      var box = root.querySelector('[data-wv-kept]'); if (!box) return;
      api('/api/workspace/backups?limit=100').then(function (d) {
        var b = (d && d.backups) || [];
        box.innerHTML = b.length ? '<div class="wv-tablewrap"><table class="wv-table"><thead><tr><th>When</th><th>File</th><th><span class="wv-sr">Restore</span></th></tr></thead><tbody>' +
          b.map(function (k) {
            return '<tr><td>' + esc(when(k.when)) + '</td><td class="wv-folder"><span class="wv-path">' + esc(k.path) + '</span><span class="wv-sub">' + esc(k.root) + '</span></td>' +
              '<td><button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-restore="' + esc(k.backup) + '" data-wv-restore-path="' + esc(k.path) + '">Restore</button></td></tr>';
          }).join('') + '</tbody></table></div>' : '<p class="wv-bar-note">Nothing has been overwritten yet.</p>';
      }).catch(function (e) { box.innerHTML = '<p class="wv-bar-note">' + esc(e.message) + '</p>'; });
    }

    function fileRow(it, openNow) {
      var m = it.meta || {};
      var delta = it.action === 'delete' ? tag('delete', 'error') : (it.is_new ? tag('new file') : '');
      var tweaked = m.tweaked_by ? tag('tweaked by ' + m.tweaked_by) : '';
      return '<li class="wv-file" data-path="' + esc(it.path) + '">' +
        '<div class="wv-filehead">' +
        '<button type="button" class="wv-toggle" aria-expanded="' + openNow + '" data-wv-open="' + esc(it.path) + '">' +
        '<span class="wv-chev" aria-hidden="true"></span><span class="wv-path">' + esc(it.path) + '</span></button>' +
        delta + tweaked + (it.conflict ? tag('changed on disk since', 'warning') : '') +
        '<span class="wv-stat" data-wv-stat></span>' +
        '<div class="wv-actions">' +
        (it.action === 'delete' ? '' : '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-tweak="' + esc(it.path) + '">Tweak</button>') +
        '<button type="button" class="dss-button dss-button--sm" data-wv-approve="' + esc(it.path) + '" data-conflict="' + (it.conflict ? 1 : 0) + '">Approve</button>' +
        '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-reject="' + esc(it.path) + '">Reject</button></div>' +
        '</div><div class="wv-body" data-wv-body' + (openNow ? '' : ' hidden') + '></div></li>';
    }

    // The project comes first (operator, 2026-11-20): the place a crew was sent
  // to, else the folder the changes sit in -- then who, then the rest.
  function placeOf(g) {
    var m = /place key (.+?), as dash\.cards lists it/.exec(String(g.goal || ''));
    if (m) return m[1];
    var p = ((g.items || [])[0] || {}).path || '';
    var parts = p.split('\\').join('/').split('/');
    var dot = parts.indexOf('.dnetlab');
    if (dot > 0) return parts[dot - 1];
    return parts.length > 1 ? parts.slice(0, -1).slice(-2).join('/') : (g.items[0] || {}).root || 'workspace';
  }

  function groupCard(g) {
      var who = g.run
        ? '<strong>' + esc(g.agent || 'an agent') + '</strong> ' + (g.driver ? tag(g.driver === 'human' ? 'asked by you' : 'on its own') : '') + (g.state ? ' ' + tag(g.state) : '')
        : '<strong>' + esc(g.agent || 'by hand') + '</strong>';
      // The job first, in plain words (2026-11-21: a change titled by the
      // crew's errand, "Keep Weave", said nothing about what changed).
      var job = g.job ? String(g.job).replace(/^ITEM \d+ \(from the card\): /, '') : '';
      var jobItem = job.split('\n')[0], jobHow = job.split('\n').slice(1).join(' ');
      var goal = g.goal ? String(g.goal).replace(/^Mission \(shared with [^)]*\): /, '').split('\nYour part:')[0].split('\nThe card')[0].slice(0, 400) : '';
      var why = job ? '<p class="wv-job">' + esc(jobItem) + '</p>' + (jobHow ? '<p class="wv-line wv-soft">' + esc(jobHow.slice(0, 400)) + '</p>' : '')
        : (goal ? '<p class="wv-line"><strong>Asked to:</strong> ' + esc(goal) + '</p>' : '');
      // What the run DID (from its record) first; what it SAID second, folded.
      var did = (g.did || []).length ? '<ul class="wv-did">' + g.did.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>' : '';
      // Its own words, shown, not folded (operator, 2026-11-22: "I'm not
      // seeing the final report"). Only the SAID part: DID is the list above,
      // from the record. The whole run (each step, its reasoning, Claude's
      // trace) is one click away on the Agents page.
      var said = String(g.summary || '');
      said = said.indexOf('SAID:') >= 0 ? said.split('SAID:').slice(1).join('SAID:').trim() : said.trim();
      var report = g.run ? '<div class="wv-line"><strong>Did:</strong>' + (did || ' <span class="wv-soft">nothing recorded yet</span>') + '</div>' +
        (said ? '<div class="wv-said"><strong>In its words:</strong><p class="wv-line">' + esc(said) + '</p></div>' : '') +
        '<p class="wv-line"><a href="#agents/' + encodeURIComponent(g.run) + '">The whole run: each step and its reasoning</a></p>' : '';
      var few = g.items.length <= OPEN_FIRST;
      return '<section class="dss-card dss-card--solid wv-group" data-wv-run="' + esc(g.run || '') + '">' +
        '<h3 class="wv-place">' + esc(placeOf(g)) + '</h3>' +
        '<div class="wv-grouphead"><div class="wv-grow">' + who + ' <span class="wv-soft">' + esc(when(g.staged_at)) + '</span></div>' +
        '<div class="wv-actions"><button type="button" class="dss-button dss-button--sm" data-wv-approve-run>Approve ' + (g.items.length === 1 ? 'it' : 'all ' + g.items.length) + '</button>' +
        '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-reject-run>Reject ' + (g.items.length === 1 ? 'it' : 'all') + '</button></div></div>' +
        why + report +
        ((g.doctrine || []).length ? '<div class="wv-warn" role="alert"><strong>Against the doctrine:</strong><ul>' +
          g.doctrine.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul></div>' : '') +
        '<ul class="wv-files">' + g.items.map(function (it) {
          var openNow = closed[it.path] ? false : (open[it.path] || few);
          if (openNow) open[it.path] = true;
          return fileRow(it, openNow);
        }).join('') + '</ul></section>';
    }

    function draw(d) {
      var groups = d.runs || [];
      if (!(d.pending || []).length) {
        pend.innerHTML = '<p class="wv-bar-note"><strong>Nothing is waiting.</strong> Every file is exactly as you left it; agents\' edits appear here before they land.</p>';
        return;
      }
      pend.innerHTML = groups.map(groupCard).join('');
      Object.keys(open).forEach(function (p) {
        if (open[p] && !editing[p]) loadDiff(pend.querySelector('[data-path="' + CSS.escape(p) + '"]'), p);
      });
    }

    function loadDiff(li, path) {
      if (!li) { delete open[path]; return; }
      var body = li.querySelector('[data-wv-body]');
      body.hidden = false;
      return api('/api/workspace/diff?path=' + encodeURIComponent(path)).then(function (d) {
        li.querySelector('[data-wv-stat]').innerHTML =
          '<span class="wv-add">+' + (d.added || 0) + '</span> <span class="wv-del">-' + (d.removed || 0) + '</span>';
        var lines = (d.diff || '(no textual difference)').split('\n');
        body.innerHTML = (d.conflict ? '<p class="wv-warn"><strong>This file changed on disk after the agent read it.</strong> Approving replaces your version; the old one is kept.</p>' : '') +
          (mode === 'sbs' ? sideBySide(lines) : unified(lines));
      }).catch(function (e) { body.textContent = 'Could not read the diff: ' + e.message; });
    }

    function tweak(li, path) {
      var body = li.querySelector('[data-wv-body]');
      body.hidden = false;
      editing[path] = true;
      body.innerHTML = '<p class="wv-soft">Reading the staged version…</p>';
      api('/api/workspace/file?path=' + encodeURIComponent(path)).then(function (d) {
        body.innerHTML = '<form class="wv-tweak" data-wv-tweak-form="' + esc(path) + '">' +
          '<p class="wv-line"><strong>Tweak the staged change.</strong> Saving keeps it staged and marks it as adjusted by you; then approve it.</p>' +
          '<textarea class="dss-input wv-editor" name="content" spellcheck="false" aria-label="Staged content of ' + esc(path) + '"></textarea>' +
          '<div class="wv-actions"><button type="submit" class="dss-button dss-button--sm">Save tweak</button>' +
          '<button type="button" class="dss-button dss-button--sm dss-button--secondary" data-wv-tweak-cancel="' + esc(path) + '">Cancel</button></div></form>';
        var ta = body.querySelector('textarea');
        ta.value = (d && d.content) || '';
        ta.rows = Math.min(30, Math.max(8, ta.value.split('\n').length + 1));
        ta.focus();
      }).catch(function (e) { editing[path] = false; body.textContent = 'Could not read it: ' + e.message; });
    }

    root.addEventListener('click', function (e) {
      var t = e.target.closest('button');
      if (!t || !root.contains(t)) return;
      var li = t.closest('[data-path]');
      var run = t.closest('[data-wv-run]');
      if (t.hasAttribute('data-wv-open')) {
        var p = t.getAttribute('data-wv-open');
        var was = !!open[p];
        t.setAttribute('aria-expanded', String(!was));
        var body = li.querySelector('[data-wv-body]');
        if (was) { body.hidden = true; delete open[p]; closed[p] = true; editing[p] = false; }
        else { open[p] = true; delete closed[p]; loadDiff(li, p); }
      } else if (t.hasAttribute('data-wv-tweak')) {
        open[t.getAttribute('data-wv-tweak')] = true;
        tweak(li, t.getAttribute('data-wv-tweak'));
      } else if (t.hasAttribute('data-wv-tweak-cancel')) {
        var cp = t.getAttribute('data-wv-tweak-cancel'); editing[cp] = false; loadDiff(li, cp);
      } else if (t.hasAttribute('data-wv-approve')) {
        var conflict = t.getAttribute('data-conflict') === '1';
        if (conflict && !ask('This file changed on disk after the agent started. Approving replaces your version (a copy is kept). Continue?')) return;
        act('approve', { path: t.getAttribute('data-wv-approve'), force: conflict }, 'Approved');
      } else if (t.hasAttribute('data-wv-reject')) {
        act('reject', { path: t.getAttribute('data-wv-reject') }, 'Rejected');
      } else if (t.hasAttribute('data-wv-approve-run')) {
        if (!ask('Approve every change in this group?')) return;
        act('approve', { paths: pathsOf(run) }, 'Approved');
      } else if (t.hasAttribute('data-wv-reject-run')) {
        if (!ask('Reject every change in this group?')) return;
        act('reject', { paths: pathsOf(run) }, 'Rejected');
      } else if (t.hasAttribute('data-wv-all-ok')) {
        if (!ask('Approve every pending change?')) return;
        act('approve', { path: '*' }, 'Approved everything');
      } else if (t.hasAttribute('data-wv-all-no')) {
        if (!ask('Reject every pending change?')) return;
        act('reject', { path: '*' }, 'Rejected everything');
      } else if (t.hasAttribute('data-wv-mode')) {
        mode = mode === 'sbs' ? 'unified' : 'sbs'; remember('sbs', mode === 'sbs'); load();
      } else if (t.hasAttribute('data-wv-grant') || t.hasAttribute('data-wv-deny')) {
        var q = t.closest('[data-wv-req]'), id = q.getAttribute('data-wv-req');
        var grant = t.hasAttribute('data-wv-grant');
        api('/api/workspace/access/' + (grant ? 'grant' : 'deny'), grant
          ? { id: id, access: q.querySelector('[data-wv-acc]').value, staging: q.querySelector('[data-wv-stg]').value === 'true' }
          : { id: id }).then(function (r) {
          toast(grant ? 'Allowed: ' + ((r && r.root) || 'the folder') + ' is usable now.' : 'Declined.');
        }).catch(function (err) { toast(err.message || 'That did not work.'); }).then(load);
      } else if (t.hasAttribute('data-wv-root-remove')) {
        var name = t.closest('[data-wv-root]').getAttribute('data-wv-root');
        if (!ask('Stop letting agents work in "' + name + '"?')) return;
        api('/api/workspace/roots/' + encodeURIComponent(name), { remove: true })
          .then(function (r) { toast('Removed ' + name + ((r && r.persisted === false) ? ' for now (the config could not be written).' : '.')); })
          .catch(function (err) { toast(err.message || 'Could not remove it.'); }).then(loadRoots);
      } else if (t.hasAttribute('data-wv-restore')) {
        var bp = t.getAttribute('data-wv-restore-path');
        if (!ask('Put back this version of ' + bp + '? What it replaces is kept too.')) return;
        api('/api/workspace/restore', { backup: t.getAttribute('data-wv-restore') }).then(function (r) {
          toast(r && r.applied ? 'Restored ' + bp + '.' : 'The restore of ' + bp + ' is waiting for approval above.');
        }).catch(function (err) { toast(err.message || 'Could not restore it.'); }).then(load);
      }
    });
    root.addEventListener('toggle', function (e) {
      var d = e.target; if (!d.matches || !d.matches('[data-wv-fold]')) return;
      remember('open.' + d.getAttribute('data-wv-fold'), d.open);
      if (d.open && d.getAttribute('data-wv-fold') === 'kept') loadKept();
    }, true);
    root.addEventListener('change', function (e) {
      var row = e.target.closest('[data-wv-root]'); if (!row) return;
      var name = row.getAttribute('data-wv-root'), change = {};
      if (e.target.hasAttribute('data-wv-root-access')) change.access = e.target.value;
      else if (e.target.hasAttribute('data-wv-root-staging')) change.staging = e.target.value === 'true';
      else return;
      api('/api/workspace/roots/' + encodeURIComponent(name), change).then(function (r) {
        toast(name + ': ' + (r.access === 'write' ? 'read and write' : 'read only') + ', ' + (r.staging ? 'edits wait for approval.' : 'edits land with a kept copy.'));
      }).catch(function (err) { toast(err.message || 'Could not change it.'); loadRoots(); });
    });
    root.addEventListener('submit', function (e) {
      var tf = e.target.closest('[data-wv-tweak-form]');
      if (tf) {
        e.preventDefault();
        var path = tf.getAttribute('data-wv-tweak-form');
        api('/api/workspace/stage', { path: path, content: tf.content.value }).then(function () {
          editing[path] = false; toast('Tweak saved; it is still staged. Approve it when it looks right.');
        }).catch(function (err) { toast(err.message || 'Could not save the tweak.'); }).then(load);
        return;
      }
      var f = e.target.closest('[data-wv-addroot]'); if (!f) return;
      e.preventDefault();
      api('/api/workspace/roots', { path: f.path.value.trim(), access: f.access.value, staging: f.staging.value === 'true' }).then(function (r) {
        toast('Agents may now work in ' + ((r && r.root) || f.path.value) + '.'); f.path.value = '';
      }).catch(function (err) { toast(err.message || 'Could not add that folder.'); }).then(loadRoots);
    });
    function pathsOf(group) {
      return Array.prototype.map.call(group.querySelectorAll('[data-path]'), function (li) { return li.getAttribute('data-path'); });
    }

    pend.innerHTML = '<p class="wv-soft">Reading what is waiting…</p>';
    load();
    listen();
    return { refresh: function () { timer = null; return load(); }, stop: stop };
  }

  window.WorkspaceView = { mount: mount };
})();
