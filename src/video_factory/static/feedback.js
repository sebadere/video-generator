(() => {
  'use strict';

  const statuses = { pending: 'Pendiente de revisión', applied: 'Usada en una revisión', blocked: 'Revisión detenida' };
  const dates = new Intl.DateTimeFormat('es-AR', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  let sequence = 0;
  function node(tag, className, text) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (text !== undefined) result.textContent = String(text);
    return result;
  }
  function versionKey(version) {
    return version ? JSON.stringify([version.storyboard_revision ?? null, version.quality_attempt ?? null, version.video_path ?? null, version.video_sha256 ?? null]) : '';
  }
  function versionLabel(version) {
    if (!version) return 'Versión por confirmar';
    return `${version.video_sha256 ? `Video ${version.video_sha256.slice(0, 8)} · ` : ''}guion ${version.storyboard_revision ?? '—'} · evaluación ${version.quality_attempt ?? '—'}`;
  }
  function dateLabel(value) {
    const date = new Date(value);
    return value && !Number.isNaN(date.getTime()) ? dates.format(date) : 'Sin fecha';
  }
  function create({ runId, request, initial, onVersionChange }) {
    const storageKey = `factory-feedback-draft:${runId}`;
    const uid = `feedback-${++sequence}`;
    let payload = null;
    let dirty = false;
    let draftVersion = null;
    let loading = false;
    let saving = false;
    let requestEpoch = 0;
    const root = node('section', 'feedback-editor');
    root.setAttribute('aria-labelledby', `${uid}-label`);
    const form = node('form', 'feedback-form');
    const heading = node('div', 'feedback-heading');
    const label = node('label', '', 'Tu opinión');
    label.id = `${uid}-label`;
    label.htmlFor = uid;
    const state = node('span', 'feedback-status', 'Cargando opiniones…');
    heading.append(label, state);
    const help = node('p', 'feedback-help', '¿Qué funciona y qué cambiarías? Podés señalar el humor, una frase, el ritmo o una escena.');
    help.id = `${uid}-help`;
    const textarea = node('textarea', 'feedback-input');
    textarea.id = uid;
    textarea.rows = 3;
    textarea.maxLength = 4000;
    textarea.placeholder = 'Por ejemplo: el inicio funciona, pero el remate explica demasiado. Que responda algo más natural.';
    textarea.setAttribute('aria-describedby', `${uid}-help ${uid}-version`);
    const version = node('p', 'feedback-version', 'Cargando la versión actual…');
    version.id = `${uid}-version`;
    const conflict = node('div', 'feedback-conflict');
    conflict.hidden = true;
    conflict.append(node('p', '', 'El video cambió desde que empezaste esta opinión. Tu borrador sigue acá. Mirá la versión actual antes de guardarlo.'));
    const rebase = node('button', 'button button-secondary button-small', 'Usar para la versión actual');
    rebase.type = 'button';
    conflict.append(rebase);
    const footer = node('div', 'feedback-footer');
    const submit = node('button', 'button button-primary button-small', 'Guardar feedback');
    submit.type = 'submit';
    const count = node('span', 'feedback-count', '0 / 4.000');
    footer.append(submit, count);
    const message = node('p', 'feedback-message');
    message.setAttribute('role', 'status');
    message.setAttribute('aria-live', 'polite');
    const retry = node('button', 'text-button feedback-retry', 'Volver a cargar opiniones');
    retry.type = 'button';
    retry.hidden = true;
    const note = node('p', 'feedback-note', 'Guardar deja tu opinión para la próxima revisión. No genera ni publica un video y mantiene las pausas vigentes.');
    const history = node('details', 'feedback-history');
    const summary = node('summary', '', 'Opiniones anteriores');
    const historyList = node('ol', 'feedback-history-list');
    history.append(summary, historyList);
    history.hidden = true;
    form.append(heading, help, textarea, version, conflict, footer, message, retry, note);
    root.append(form, history);

    try {
      const saved = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
      if (saved && typeof saved.comment === 'string') {
        textarea.value = saved.comment;
        draftVersion = saved.version || null;
        dirty = true;
        message.textContent = 'Borrador recuperado. Todavía no está guardado como opinión.';
      }
    } catch { /* The editor still works when session storage is unavailable. */ }

    function persistDraft() {
      try { sessionStorage.setItem(storageKey, JSON.stringify({ comment: textarea.value, version: draftVersion })); }
      catch { /* Keep the in-memory draft throughout polling and rendering. */ }
    }
    function controls() {
      const mismatch = dirty && draftVersion && payload?.version && versionKey(draftVersion) !== versionKey(payload.version);
      conflict.hidden = !mismatch;
      submit.disabled = saving || !payload?.version || !textarea.value.trim() || !dirty || Boolean(mismatch);
      submit.textContent = saving ? 'Guardando…' : 'Guardar feedback';
      rebase.disabled = saving;
      count.textContent = `${textarea.value.length.toLocaleString('es-AR')} / 4.000`;
      version.textContent = `${dirty ? 'Opinión sobre' : 'Versión actual'}: ${versionLabel(dirty && draftVersion ? draftVersion : payload?.version)}`;
    }
    function setMessage(text, error = false) {
      message.textContent = text;
      message.classList.toggle('feedback-message-error', error);
    }
    function update(next) {
      if (!next || saving) return;
      // A poll started before a save must not roll the saved opinion back.
      const oldLatest = payload?.latest;
      const newLatest = next.latest;
      if (oldLatest && (!newLatest || new Date(newLatest.created_at) < new Date(oldLatest.created_at))) return;
      if (oldLatest && newLatest?.id === oldLatest.id && new Date(newLatest.status_changed_at) < new Date(oldLatest.status_changed_at)) return;
      if (payload?.version && versionKey(payload.version) !== versionKey(next.version) && onVersionChange) onVersionChange(next.version);
      payload = next;
      if (dirty && !draftVersion) { draftVersion = next.version; persistDraft(); }
      if (!dirty && document.activeElement !== textarea) {
        textarea.value = next.latest?.comment || '';
        draftVersion = next.version;
      }
      state.textContent = next.latest ? statuses[next.latest.status] || 'Opinión guardada' : 'Sin opiniones todavía';
      state.dataset.status = next.latest?.status || 'empty';
      const entries = Array.isArray(next.history) ? next.history : next.latest ? [next.latest] : [];
      history.hidden = !entries.length;
      summary.textContent = `Historial de opiniones (${next.total_count ?? entries.length})`;
      historyList.replaceChildren();
      for (const entry of entries.slice(0, 5)) {
        const item = node('li');
        item.append(node('div', 'feedback-history-meta', `${dateLabel(entry.created_at)} · ${statuses[entry.status] || 'Guardada'}`));
        item.append(node('p', 'feedback-history-comment', entry.comment || ''));
        item.append(node('small', 'feedback-version', `Sobre: ${versionLabel(entry.version)}`));
        if (entry.status === 'applied' && entry.applied_revision !== null && entry.applied_revision !== undefined) item.append(node('p', 'feedback-version', `Usada en la revisión de guion ${entry.applied_revision}.`));
        if (entry.blocked_reason) item.append(node('p', 'feedback-blocked-reason', entry.blocked_reason));
        historyList.append(item);
      }
      if (entries.length > 5) historyList.append(node('li', 'feedback-note', 'Se muestran las cinco opiniones más recientes.'));
      const blockers = (next.iteration_blockers || []).map((item) => item.message).filter(Boolean);
      note.textContent = `Guardar deja tu opinión para la próxima revisión. No genera ni publica un video.${blockers.length ? ` ${blockers.join('. ')}.` : ' Mantiene las pausas vigentes.'}`;
      retry.hidden = true;
      controls();
    }
    async function refresh() {
      if (loading || saving) return;
      loading = true;
      const epoch = ++requestEpoch;
      try {
        const next = await request(`/api/runs/${encodeURIComponent(runId)}/feedback`);
        if (epoch === requestEpoch) {
          update(next);
          if (message.classList.contains('feedback-message-error')) setMessage(dirty ? 'Tu borrador se conserva. Podés volver a guardarlo.' : 'Opiniones actualizadas.');
        }
      } catch (error) {
        if (epoch === requestEpoch) {
          state.textContent = error.status === 404 ? 'Guardado no disponible' : 'No se pudo actualizar';
          setMessage(error.status === 404
            ? 'El guardado de opiniones todavía no está disponible en este panel. Tu borrador se conserva. Volvé a cargar las opiniones para reintentar.'
            : error.message || 'No pudimos cargar las opiniones. Tu borrador se conserva.', true);
          retry.hidden = false;
        }
      } finally { loading = false; controls(); }
    }
    textarea.addEventListener('input', () => {
      if (!dirty) draftVersion = payload?.version || null;
      dirty = true;
      persistDraft();
      setMessage('Borrador sin guardar.');
      controls();
    });
    rebase.addEventListener('click', () => {
      draftVersion = payload?.version || null;
      persistDraft();
      setMessage('Borrador asociado a la versión actual. Guardalo cuando termines.');
      controls();
    });
    retry.addEventListener('click', refresh);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      const comment = textarea.value.trim();
      if (!comment || comment.length > 4000) { setMessage('Escribí una opinión de hasta 4.000 caracteres.', true); return; }
      const submittedText = textarea.value;
      const submittedVersion = draftVersion || payload.version;
      saving = true;
      ++requestEpoch;
      controls();
      setMessage('Guardando tu opinión…');
      try {
        const next = await request(`/api/runs/${encodeURIComponent(runId)}/feedback`, {
          method: 'POST', body: JSON.stringify({ comment, expected_version: submittedVersion }),
        });
        saving = false;
        if (textarea.value === submittedText) {
          dirty = false;
          textarea.value = comment;
          draftVersion = next.version;
          try { sessionStorage.removeItem(storageKey); } catch { /* Already kept in memory. */ }
        }
        update(next);
        setMessage(dirty ? 'Opinión guardada. Tus cambios posteriores siguen como borrador.' : 'Opinión guardada. La próxima revisión sigue pendiente.');
      } catch (error) {
        saving = false;
        setMessage(error.status === 409 ? 'La versión cambió. Tu opinión no se guardó; revisá el aviso y conservá o ajustá el borrador.' : error.message || 'No pudimos confirmar el guardado. Tu borrador se conserva.', true);
        retry.hidden = false;
        if (error.status === 409) await refresh();
      } finally { saving = false; controls(); }
    });
    controls();
    if (initial) update(initial); else refresh();
    return { node: root, update, refresh, getVersion: () => payload?.version || null };
  }
  window.FactoryFeedback = Object.freeze({ create });
})();
