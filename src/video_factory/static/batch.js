(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const batchId = decodeURIComponent(location.pathname.split('/').filter(Boolean).pop() || '');
  if (batchId) $('batch-live-link').href = '/live?' + new URLSearchParams({ batch: batchId });
  const cards = new Map();
  const statusLabels = { approved: 'Por confirmar', ready: 'Listo para revisar', published: 'Publicado', blocked: 'Detenido', failed: 'Pendiente de resolver', queued: 'En espera', producing: 'En producción', generating: 'Generando escenas', rendering: 'Montando', reviewing: 'En revisión', pending: 'Pendiente', not_started: 'Pendiente', batch_pending: 'En preparación' };
  const dates = new Intl.DateTimeFormat('es-AR', { hour: '2-digit', minute: '2-digit' });
  let loading = false;
  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    try { const token = sessionStorage.getItem('factory-token'); if (token) headers.set('X-Factory-Token', token); } catch { /* No token configured. */ }
    if (options.body) headers.set('Content-Type', 'application/json');
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), options.raw ? 90000 : 30000);
    try {
      const response = await fetch(path, { ...options, headers, signal: controller.signal, cache: 'no-store' });
      if (!response.ok) {
        let message = 'No se pudo completar la solicitud. Tu borrador se conserva.';
        try { const payload = await response.json(); if (typeof payload.detail === 'string') message = payload.detail; } catch { /* Fall back to the status below. */ }
        if ([401, 403].includes(response.status)) { message = 'Ingresá el token del panel para continuar.'; $('batch-access').hidden = false; }
        const error = new Error(message);
        error.status = response.status;
        throw error;
      }
      return options.raw ? response : response.json();
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('La solicitud tardó demasiado. Actualizá para comprobar si se guardó; tu borrador sigue acá.');
      throw error;
    } finally { clearTimeout(timer); }
  }
  function makeCard(piece, index) {
    const card = element('article', 'batch-piece');
    const heading = element('div', 'batch-piece-heading');
    const kicker = element('p', 'batch-piece-kicker');
    const title = element('h2');
    const status = element('span', 'badge badge-neutral');
    heading.append(kicker, title, status);
    const media = element('div', 'batch-player');
    const placeholder = element('div', 'batch-video-placeholder');
    const mark = element('span', 'batch-video-mark', '▷');
    mark.setAttribute('aria-hidden', 'true');
    const mediaLabel = element('p');
    const play = element('button', 'button button-primary', 'Ver video');
    play.type = 'button';
    const mediaError = element('p', 'batch-video-error');
    mediaError.setAttribute('role', 'status');
    placeholder.append(mark, mediaLabel, play, mediaError);
    const player = element('video');
    player.controls = true;
    player.playsInline = true;
    player.preload = 'metadata';
    player.hidden = true;
    media.append(placeholder, player);
    const content = element('div', 'batch-piece-content');
    card.append(heading, media, content);
    let current = piece;
    let feedback = null;
    let blobUrl = null;
    let videoVersion = '';
    let downloading = false;
    player.addEventListener('error', () => {
      placeholder.hidden = false;
      player.hidden = true;
      mediaError.textContent = 'No se pudo reproducir el video. Podés intentar cargarlo de nuevo.';
      if (blobUrl) { URL.revokeObjectURL(blobUrl); blobUrl = null; }
    });
    play.addEventListener('click', async () => {
      if (downloading || !current.run_id) return;
      const requestedRun = current.run_id;
      const requestedVersion = videoVersion;
      const hash = current.version?.video_sha256 || current.feedback?.version?.video_sha256;
      downloading = true;
      play.disabled = true;
      play.textContent = 'Cargando video…';
      mediaError.textContent = '';
      try {
        const response = await request(`/api/runs/${encodeURIComponent(requestedRun)}/video${hash ? `?version=${encodeURIComponent(hash)}` : ''}`, { raw: true });
        const blob = await response.blob();
        if (current.run_id !== requestedRun || requestedVersion !== videoVersion) { mediaError.textContent = 'Hay una versión nueva. Volvé a abrir el video.'; return; }
        if (blobUrl) URL.revokeObjectURL(blobUrl);
        blobUrl = URL.createObjectURL(blob);
        player.src = blobUrl;
        player.hidden = false;
        placeholder.hidden = true;
        player.play().catch(() => { /* Playback may require another user gesture after download. */ });
      } catch (error) { mediaError.textContent = error.message; }
      finally { downloading = false; play.disabled = false; play.textContent = 'Ver video'; }
    });
    function update(next) {
      current = next;
      kicker.textContent = `VIDEO ${String(next.position ?? index + 1).padStart(2, '0')}`;
      title.textContent = next.title || 'Pieza en preparación';
      status.textContent = next.approved ? next.status === 'published' ? 'Publicado' : 'Aprobado' : statusLabels[next.status] || 'En preparación';
      status.className = `badge badge-${next.approved ? 'green' : ['blocked', 'failed'].includes(next.status) ? 'red' : 'neutral'}`;
      const available = Boolean(next.video_url || next.video_path);
      play.hidden = !available;
      mediaLabel.textContent = available ? 'Video listo para ver' : 'Todavía no hay un video terminado.';
      const nextVersion = JSON.stringify(next.version || next.feedback?.version || next.video_url || next.video_path || '');
      if (videoVersion && nextVersion !== videoVersion && blobUrl) {
        player.pause();
        player.removeAttribute('src');
        player.load();
        URL.revokeObjectURL(blobUrl);
        blobUrl = null;
        player.hidden = true;
        placeholder.hidden = false;
        mediaLabel.textContent = 'Hay una versión nueva para ver.';
      }
      videoVersion = nextVersion;
      player.setAttribute('aria-label', `Video: ${next.title || 'pieza de la tanda'}`);
      if (next.run_id && !feedback) {
        feedback = window.FactoryFeedback.create({ runId: next.run_id, request, initial: next.feedback });
        content.replaceChildren(feedback.node);
      } else if (feedback && next.feedback) feedback.update(next.feedback);
      else if (!next.run_id && !content.children.length) content.append(element('p', 'batch-piece-note', 'Podrás dejar una opinión cuando se prepare esta pieza.'));
    }
    update(piece);
    return { node: card, update, dispose: () => { if (blobUrl) URL.revokeObjectURL(blobUrl); } };
  }
  function render(batch) {
    const pieces = Array.isArray(batch.pieces) ? batch.pieces : [];
    if (pieces.length && pieces.every(piece => piece.category === 'Gesta Club')) {
      document.title = 'Gesta Club · Reels para tesorería';
      document.querySelector('.batch-brand').textContent = 'GESTA CLUB';
      document.querySelector('.batch-intro .eyebrow').textContent = 'GESTA CLUB';
      document.querySelector('.batch-intro h1').textContent = 'Reels para tesorería';
    }
    const approved = batch.approved_exports ?? pieces.filter((piece) => piece.approved && piece.video_url).length;
    $('batch-summary').replaceChildren(element('strong', '', `${approved} de ${batch.total ?? pieces.length} videos aprobados`), element('span', '', 'Cada opinión queda vinculada a la versión que estás revisando.'));
    $('batch-demo').hidden = batch.mode !== 'demo';
    const providerHold = batch.provider_hold?.status === 'active';
    $('batch-hold').hidden = !batch.paused && !providerHold;
    $('batch-hold').textContent = providerHold ? 'La generación está detenida por el límite del proveedor. Podés mirar los videos y guardar opiniones; la pausa se mantiene.' : 'La fábrica está en pausa. Podés mirar los videos y guardar opiniones para la próxima revisión.';
    const container = $('batch-pieces');
    const wanted = new Set();
    pieces.forEach((piece, index) => {
      const key = String(piece.position ?? index);
      wanted.add(key);
      if (!cards.has(key)) cards.set(key, makeCard(piece, index)); else cards.get(key).update(piece);
      const card = cards.get(key).node;
      if (container.children[index] !== card) container.insertBefore(card, container.children[index] || null);
    });
    for (const [key, card] of cards) {
      if (!wanted.has(key)) { card.dispose(); card.node.remove(); cards.delete(key); }
    }
    if (!pieces.length) $('batch-summary').textContent = 'Esta tanda todavía no tiene piezas.';
  }
  async function refresh() {
    if (loading) return;
    loading = true;
    $('batch-refresh').disabled = true;
    try {
      render(await request(`/api/batches/${encodeURIComponent(batchId)}`));
      $('batch-error').hidden = true;
      $('batch-access').hidden = true;
      $('batch-updated').textContent = `Actualizado a las ${dates.format(new Date())}`;
    } catch (error) {
      $('batch-error').textContent = error.message || 'No pudimos actualizar la tanda. Las opiniones que estabas escribiendo se conservan.';
      $('batch-error').hidden = false;
    } finally { loading = false; $('batch-refresh').disabled = false; }
  }
  $('batch-refresh').addEventListener('click', refresh);
  $('batch-token-form').addEventListener('submit', (event) => {
    event.preventDefault();
    try { sessionStorage.setItem('factory-token', $('batch-token').value.trim()); $('batch-token').value = ''; refresh(); }
    catch { $('batch-error').textContent = 'El navegador no permite guardar el acceso para esta sesión.'; $('batch-error').hidden = false; }
  });
  window.addEventListener('beforeunload', () => cards.forEach((card) => card.dispose()));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
})();
