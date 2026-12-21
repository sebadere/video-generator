(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const money = new Intl.NumberFormat('es-AR', { style: 'currency', currency: 'USD', maximumFractionDigits: 2 });
  const numbers = new Intl.NumberFormat('es-AR', { maximumFractionDigits: 1 });
  const dates = new Intl.DateTimeFormat('es-AR', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
  const labels = { overview: 'Resumen', references: 'Referencias', production: 'Producción', results: 'Resultados', settings: 'Configuración' };
  const toneLabels = { broad: 'Humor amplio', irreverent: 'Irreverente' };
  const familyLabels = { absurd_daily: 'Cotidiano absurdo', impossible_transformation: 'Transformación imposible' };
  const statusLabels = {
    queued: 'En cola', pending: 'Pendiente', researching: 'Investigando', analyzing: 'Analizando',
    planning: 'Guion en desarrollo', scripted: 'Guion listo', scripting: 'Escribiendo',
    policy_check: 'Revisión editorial', producing: 'Produciendo', generating: 'Generando escenas',
    rendering: 'Montando', reviewing: 'Evaluando', quality_check: 'Control de calidad',
    approved: 'Aprobado', ready: 'Listo', completed: 'Completado', published: 'Publicado',
    publishing: 'Publicando', submitted: 'Enviado', blocked: 'Bloqueado', rejected: 'Descartado',
    failed: 'Falló', unknown: 'Por reconciliar', paused: 'En pausa', simulated: 'Simulado',
    demo_complete: 'Demo completa', error: 'Error', running: 'En proceso', batch_pending: 'En preparación',
  };
  const readyStatuses = new Set(['approved', 'ready', 'completed', 'published', 'demo_complete']);
  const attentionStatuses = new Set(['blocked', 'rejected', 'failed', 'unknown', 'error']);
  const metricsLabels = {
    insufficient_sample: 'Todavía faltan piezas para comparar las aperturas.',
    insufficient_data: 'Todavía no hay suficiente información comparable.',
    inconclusive: 'La evidencia todavía no permite elegir una variante.',
    promoted: 'La variante cumple los criterios de mejora.',
    promote: 'La variante cumple los criterios de mejora.',
    keep_balanced: 'Se mantiene una mezcla equilibrada de aperturas.',
    calibration: 'Estamos construyendo la referencia inicial.',
    conflicting_assignment: 'Una pieza tiene asignaciones contradictorias.',
    group_mismatch: 'Hay registros que no corresponden al mismo grupo.',
    identity_mismatch: 'Una observación no corresponde a la pieza o cuenta asignada.',
    coverage_imbalance: 'La cobertura de datos difiere demasiado entre las aperturas.',
    unbalanced_assignment: 'La asignación entre tonos y familias no está equilibrada.',
    unknown_stratum: 'Hay piezas sin una familia o tono reconocible.',
    incomparable_strata: 'Las aperturas todavía no tienen grupos comparables.',
    relative_lift_undefined: 'Todavía no se puede calcular una mejora relativa.',
    minimum_lift_not_met: 'La mejora estimada no alcanza el mínimo del 20%.',
    uncertain_improvement: 'La incertidumbre todavía no respalda una mejora.',
    reach_guardrail_unverifiable: 'Faltan datos para verificar el alcance.',
    retention_guardrail_unverifiable: 'Faltan datos para verificar la retención.',
    reach_deterioration: 'El alcance cae más de lo permitido.',
    retention_deterioration: 'La retención cae más de lo permitido.',
    simulated_data: 'Los datos simulados no habilitan cambios en la estrategia real.',
    mixed_metric_definitions: 'Las definiciones de métricas no son comparables.',
    mixed_simulation_modes: 'Las observaciones simuladas y reales se evalúan por separado.',
    unassigned_group_records: 'Algunos registros no tienen cuenta o plataforma identificada.',
    no_experiment_records: 'Todavía no hay piezas asignadas al experimento.',
  };

  let state = null;
  let loading = false;
  let catalogOffset = 0;
  let catalogRequest = 0;
  let filter = 'all';
  let toastTimer;
  const renderCache = new Map();
  const blobUrls = new Map();
  const feedbackEditors = new Map();

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function setText(id, value) { $(id).textContent = value; }
  function numeric(value) {
    if (value === null || value === undefined || value === '') return null;
    const result = Number(value);
    return Number.isFinite(result) ? result : null;
  }
  function formatNumber(value) { const number = numeric(value); return number === null ? '—' : numbers.format(number); }
  function formatMoney(value) { const number = numeric(value); return number === null ? '—' : money.format(number); }
  function formatDate(value) {
    if (!value) return 'Sin fecha';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? 'Sin fecha' : dates.format(date);
  }
  function token() { try { return sessionStorage.getItem('factory-token') || ''; } catch { return ''; } }
  function isFresh(key, data) {
    const serialized = JSON.stringify(data);
    if (renderCache.get(key) === serialized) return false;
    renderCache.set(key, serialized);
    return true;
  }
  function safeLink(value) {
    try {
      const url = new URL(value);
      return ['https:', 'http:'].includes(url.protocol) ? url.href : null;
    } catch { return null; }
  }
  function badge(text, variant = 'neutral') { return element('span', `badge badge-${variant}`, text); }
  function statusBadge(status) {
    const color = readyStatuses.has(status) ? 'green' : attentionStatuses.has(status) ? 'red' : status === 'queued' || status === 'pending' ? 'neutral' : 'blue';
    return badge(statusLabels[status] || status || 'Pendiente', color);
  }
  function emptyState(title, description, icon = '◌') {
    const box = element('div', 'empty-state');
    const image = element('span', 'empty-icon', icon);
    image.setAttribute('aria-hidden', 'true');
    box.append(image, element('strong', '', title), element('p', '', description));
    return box;
  }
  function notify(message, error = false) {
    const node = $('toast');
    clearTimeout(toastTimer);
    node.textContent = message;
    node.className = `toast${error ? ' error' : ''}`;
    node.hidden = false;
    toastTimer = setTimeout(() => { node.hidden = true; }, error ? 7000 : 4000);
  }
  function errorMessage(error) {
    if (error.name === 'AbortError') return 'La solicitud tardó demasiado. Actualizá para comprobar su estado antes de repetirla.';
    return error.message || 'No se pudo completar la solicitud.';
  }
  async function request(path, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    const headers = new Headers(options.headers || {});
    if (token()) headers.set('X-Factory-Token', token());
    if (options.body) headers.set('Content-Type', 'application/json');
    try {
      const response = await fetch(path, { ...options, headers, signal: controller.signal, cache: 'no-store' });
      if (!response.ok) {
        let message = `${response.status}: no se pudo completar la solicitud.`;
        try {
          const payload = await response.json();
          if (typeof payload.detail === 'string') message = payload.detail;
          else if (Array.isArray(payload.detail)) message = payload.detail.map((item) => item.msg).join('. ');
          else if (typeof payload.error === 'string') message = payload.error;
        } catch { /* The status remains useful for non-JSON failures. */ }
        if (response.status === 401 || response.status === 403) message = 'Acceso no autorizado. Revisá el token del panel en Configuración.';
        const error = new Error(message);
        error.status = response.status;
        throw error;
      }
      return options.raw ? response : response.status === 204 ? null : response.json();
    } finally { clearTimeout(timer); }
  }
  async function action(button, task) {
    if (button) button.disabled = true;
    try { await task(); await refresh(); }
    catch (error) { notify(errorMessage(error), true); }
    finally { if (button) button.disabled = button.id === 'create-button' && Boolean(state?.paused); }
  }
  function openView(view, updateHash = true) {
    if (!labels[view]) view = 'overview';
    document.querySelectorAll('.view').forEach((node) => { node.hidden = node.id !== `view-${view}`; });
    document.querySelectorAll('[data-view]').forEach((node) => {
      const active = node.dataset.view === view;
      node.classList.toggle('active', active);
      if (active) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current');
    });
    setText('current-view', labels[view]);
    if (view === 'references') loadCatalog(catalogOffset);
    if (updateHash) history.replaceState(null, '', `#${view}`);
  }

  function renderBudget() {
    const budget = state.budget || {};
    setText('budget-spent', formatMoney(budget.spent));
    setText('budget-limit', formatMoney(budget.limit));
    setText('budget-available', formatMoney(budget.available));
    setText('budget-reserved', formatMoney(budget.reserved));
    setText('storage-provision', formatMoney(budget.storage_provision ?? 0));
    setText('candidate-limit', formatMoney(state.settings?.candidate_budget));
    const limit = numeric(budget.limit) || 1;
    const spent = Math.min(100, Math.max(0, (numeric(budget.spent) || 0) * 100 / limit));
    const reserved = Math.min(100 - spent, Math.max(0, (numeric(budget.reserved) || 0) * 100 / limit));
    $('budget-spent-bar').style.width = `${spent}%`;
    $('budget-reserved-bar').style.width = `${reserved}%`;
    $('budget-progress').setAttribute('aria-valuenow', String(Math.round(spent + reserved)));
    $('budget-progress').setAttribute('aria-valuetext', `${formatMoney(budget.spent)} contabilizados con estimaciones conservadoras; ${formatMoney(budget.reserved)} reservados`);
  }
  function normalizeSnapshots() {
    return (state.metrics || []).map((item) => item.snapshot || item.data || item);
  }
  function primaryMetric() {
    const groups = (state.metrics_summary?.groups || []).filter((item) => item.platform === 'instagram' && !item.simulated && Number(item.target_hours) === 168);
    return groups.length === 1 ? groups[0].shares_per_1000_reached : null;
  }
  function renderStats() {
    const runs = state.runs || [];
    const references = state.references || [];
    const publications = (state.publications || []).filter((item) => item.status === 'published');
    const audiovisual = references.filter((item) => (item.coverage || item.analysis?.coverage) === 'video').length;
    setText('stat-originals', formatNumber(runs.length));
    setText('stat-target', `Meta mensual: ${formatNumber(state.settings?.monthly_originals)} originales`);
    setText('stat-publications', formatNumber(publications.length));
    setText('stat-publication-detail', state.mode === 'demo' ? 'Confirmaciones simuladas' : 'Con publicación confirmada');
    setText('stat-references', formatNumber(audiovisual));
    setText('stat-coverage', `De ${references.length} referencias registradas`);
    setText('stat-sharing', formatNumber(primaryMetric()));
    setText('reference-count', references.length);
    setText('run-count', runs.length);
  }
  function renderRecent() {
    const runs = (state.runs || []).slice(0, 5);
    if (!isFresh('recent', runs)) return;
    const container = $('recent-runs');
    container.replaceChildren();
    if (!runs.length) { container.append(emptyState('Todo empieza con una buena idea.', 'Proponé el primer tema y seguí su recorrido desde el guion hasta el video.', '▷')); return; }
    for (const run of runs) {
      const row = element('div', 'recent-row');
      const mark = element('div', `run-mark ${run.tone === 'irreverent' ? 'irreverent' : ''}`, '▷');
      mark.setAttribute('aria-hidden', 'true');
      const main = element('div', 'row-main');
      main.append(element('strong', '', run.title || 'Nueva idea en desarrollo'), element('small', '', `${toneLabels[run.tone] || 'Tono pendiente'} · ${formatDate(run.created_at)}`));
      row.append(mark, main, statusBadge(run.status), element('span', 'row-cost', formatMoney(run.cost)));
      container.append(row);
    }
  }
  function qualityNode(report) {
    const container = element('div');
    const scores = [ ['Apertura', report.hook_clarity], ['Remate', report.punchline_clarity], ['Coherencia', report.visual_coherence], ['Audiovisual', report.audiovisual_execution] ];
    const grid = element('div', 'quality-grid');
    for (const [label, value] of scores) {
      const number = numeric(value);
      const cell = element('div', `quality-cell${number !== null && number < 4 ? ' failed' : ''}`);
      cell.append(element('span', '', label), element('strong', '', number === null ? '—' : `${number}/5`));
      grid.append(cell);
    }
    container.append(grid);
    const gates = element('div', 'gate-status');
    for (const [label, value] of [['Técnica', report.technical_passed], ['Política', report.policy?.allowed], ['Originalidad', report.policy?.original], ['Sin ambigüedad', report.policy?.unambiguous]]) {
      gates.append(element('span', `gate-item ${value === true ? 'passed' : value === false ? 'failed' : ''}`, `${value === true ? '✓' : value === false ? '×' : '—'} ${label}`));
    }
    container.append(gates);
    const reasons = [...(report.reasons || []), ...(report.policy?.reasons || [])];
    if (reasons.length) {
      const list = element('ul', 'reasons-list');
      [...new Set(reasons)].forEach((reason) => list.append(element('li', '', reason)));
      container.append(list);
    }
    return container;
  }
  function renderProduction() {
    // Do not detach an editor while the user is typing or submitting feedback.
    const container = $('production-list');
    if (container.contains(document.activeElement) && document.activeElement.closest('.feedback-editor')) return;
    const query = $('run-search').value.trim().toLocaleLowerCase('es');
    const runs = (state.runs || []).filter((run) => {
      const matchesFilter = filter === 'all' || filter === 'ready' && readyStatuses.has(run.status) || filter === 'attention' && attentionStatuses.has(run.status) || filter === 'active' && !readyStatuses.has(run.status) && !attentionStatuses.has(run.status);
      return matchesFilter && (!query || `${run.title || ''} ${run.id || ''}`.toLocaleLowerCase('es').includes(query));
    });
    if (!isFresh('production', { runs, filter, query })) return;
    const opened = new Set([...container.querySelectorAll('details[open]')].map((node) => node.dataset.runId));
    container.replaceChildren();
    if (!runs.length) { container.append(emptyState('Todavía no hay piezas en esta vista.', filter === 'all' ? 'Creá una idea desde Resumen para poner la fábrica en marcha.' : 'Probá otro filtro para ver las demás producciones.', '▷')); return; }
    for (const run of runs) {
      const card = element('article', 'production-card');
      const top = element('div', 'production-top');
      const heading = element('div');
      heading.append(element('h3', '', run.title || 'Nueva idea en desarrollo'));
      const meta = element('div', 'run-meta');
      [toneLabels[run.tone], familyLabels[run.family], run.hook_variant === 'calibration' ? 'Calibración' : run.hook_variant ? `Apertura ${run.hook_variant}` : null, formatDate(run.created_at), formatMoney(run.cost)].filter(Boolean).forEach((item) => meta.append(element('span', '', item)));
      heading.append(meta);
      top.append(heading, statusBadge(run.status));
      card.append(top);
      if (run.error) card.append(element('p', 'run-error', run.error));
      const actions = element('div', 'run-actions');
      if (run.video_url || run.video_path || readyStatuses.has(run.status)) {
        const preview = element('button', 'button button-secondary button-small', 'Ver video');
        preview.type = 'button';
        preview.dataset.preview = 'true';
        preview.addEventListener('click', () => action(preview, async () => {
          let player = card.querySelector('video');
          if (player) { player.hidden = !player.hidden; preview.textContent = player.hidden ? 'Ver video' : 'Ocultar video'; return; }
          const feedbackState = await request(`/api/runs/${encodeURIComponent(run.id)}/feedback`);
          feedbackEditors.get(run.id)?.update(feedbackState);
          const version = feedbackState.version;
          const hash = version?.video_sha256;
          const key = `${run.id}:${hash || run.video_url || run.video_path || ''}`;
          if (!blobUrls.has(key)) {
            const response = await request(`/api/runs/${encodeURIComponent(run.id)}/video${hash ? `?version=${encodeURIComponent(hash)}` : ''}`, { raw: true });
            const blob = await response.blob();
            if (hash && feedbackEditors.get(run.id)?.getVersion()?.video_sha256 !== hash) throw new Error('Hay una versión nueva. Volvé a abrir el video.');
            blobUrls.set(key, URL.createObjectURL(blob));
          }
          player = element('video', 'video-preview');
          player.controls = true;
          player.playsInline = true;
          player.preload = 'metadata';
          player.src = blobUrls.get(key);
          player.setAttribute('aria-label', `Video: ${run.title || 'producción'}`);
          card.append(player);
          preview.textContent = 'Ocultar video';
        }));
        actions.append(preview);
      }
      if (['failed', 'blocked'].includes(run.status)) {
        const retry = element('button', 'button button-secondary button-small', 'Reintentar dentro de los límites');
        retry.type = 'button';
        retry.addEventListener('click', () => action(retry, async () => {
          await request(`/api/runs/${encodeURIComponent(run.id)}/retry`, { method: 'POST' });
          notify('Se solicitó un nuevo intento con los controles vigentes.');
        }));
        actions.append(retry);
      }
      if (actions.children.length) card.append(actions);
      if (!feedbackEditors.has(run.id)) feedbackEditors.set(run.id, window.FactoryFeedback.create({ runId: run.id, request, onVersionChange: () => {
        const host = feedbackEditors.get(run.id)?.node.parentElement;
        const player = host?.querySelector('video');
        if (player) { player.pause(); player.remove(); }
        const preview = host?.querySelector('[data-preview]');
        if (preview) preview.textContent = 'Ver video actualizado';
      } }));
      card.append(feedbackEditors.get(run.id).node);
      const details = element('details', 'run-details');
      details.dataset.runId = String(run.id);
      details.open = opened.has(String(run.id));
      details.append(element('summary', '', 'Ver controles y recorrido'));
      if (run.quality) details.append(qualityNode(run.quality));
      else details.append(element('p', 'muted', 'La evaluación del video aparecerá cuando termine la producción.'));
      if (Array.isArray(run.events) && run.events.length) {
        const events = element('ol', 'event-list');
        for (const event of run.events) {
          const row = element('li');
          const label = typeof event === 'string' ? event : event.message || event.detail || event.stage || event.event || event.type || 'Etapa registrada';
          row.append(element('time', '', formatDate(event.created_at || event.at || event.timestamp)), element('span', '', typeof label === 'string' ? label : JSON.stringify(label)));
          events.append(row);
        }
        details.append(events);
      }
      card.append(details);
      container.append(card);
    }
  }
  async function loadCatalog(offset) {
    const sequence = ++catalogRequest;
    const list = $('catalog-list');
    $('catalog-prev').disabled = true;
    $('catalog-next').disabled = true;
    try {
      const page = await request(`/api/catalogs/modo-absurdo?offset=${offset}&limit=20`);
      if (sequence !== catalogRequest) return;
      catalogOffset = page.offset;
      list.replaceChildren();
      const end = page.offset + page.items.length;
      setText('catalog-count', page.total ? `${page.offset + 1}–${end} de ${formatNumber(page.total)}` : 'Sin entradas');
      for (const item of page.items) {
        const row = element('details', 'evidence-details');
        const name = item.title || item.shortcode;
        const label = item.creator ? `${item.creator} · ${name}` : name;
        const summary = element('summary', '', item.selected_rank ? `#${item.selected_rank} · ${label}` : label);
        const coverage = item.visual_sampling ? `${formatNumber(item.observed_frames)} fotogramas observados` : 'Sin revisión visual';
        summary.append(document.createTextNode(` · ${coverage}`));
        row.append(summary);
        const link = element('a', 'reference-link', 'Abrir publicación ↗');
        link.href = safeLink(item.url);
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        row.append(link);
        for (const evidence of item.ai_evidence || []) row.append(element('p', '', evidence));
        for (const source of item.sources || []) {
          const href = safeLink(source);
          if (!href || href === link.href) continue;
          const anchor = element('a', 'reference-link', new URL(href).hostname);
          anchor.href = href;
          anchor.target = '_blank';
          anchor.rel = 'noopener noreferrer';
          row.append(anchor, document.createTextNode(' '));
        }
        list.append(row);
      }
      $('catalog-prev').disabled = page.offset === 0;
      $('catalog-next').disabled = end >= page.total;
    } catch (error) {
      if (sequence !== catalogRequest) return;
      list.replaceChildren(element('p', '', errorMessage(error)));
      setText('catalog-count', '');
    }
  }

  function renderReferences() {
    const references = state.references || [];
    if (!isFresh('references', { references, coverage: state.coverage })) return;
    const counts = { video: 0, image: 0, metadata: 0 };
    references.forEach((item) => { const type = item.coverage || item.analysis?.coverage || 'metadata'; counts[type] = (counts[type] || 0) + 1; });
    $('coverage-summary').replaceChildren();
    for (const [key, title] of [['video', 'Video disponible'], ['image', 'Solo imagen'], ['metadata', 'Solo metadatos']]) {
      const cell = element('div', 'coverage-item');
      cell.append(element('strong', '', counts[key]), element('span', '', title));
      $('coverage-summary').append(cell);
    }
    const list = $('reference-list');
    list.replaceChildren();
    if (!references.length) { list.append(emptyState('Una biblioteca por descubrir.', 'Sumá referencias o conectá la búsqueda. Cada análisis indicará qué información pudo observar.', '⌕')); return; }
    for (const reference of references) {
      const card = element('article', 'reference-card');
      const top = element('div', 'reference-top');
      const coverage = reference.coverage || reference.analysis?.coverage || 'metadata';
      const coverageLabels = { video: 'VIDEO', image: 'IMAGEN', metadata: 'METADATOS' };
      top.append(element('strong', '', reference.creator || 'Creador sin identificar'), badge(coverageLabels[coverage] || coverage, coverage === 'video' ? 'green' : 'neutral'));
      card.append(top);
      card.append(element('p', '', reference.analysis?.summary || reference.caption || 'Análisis pendiente. No se infieren escenas, movimiento ni audio sin evidencia.'));
      const link = safeLink(reference.url);
      if (link) { const anchor = element('a', 'reference-link', 'Ver origen ↗'); anchor.href = link; anchor.target = '_blank'; anchor.rel = 'noopener noreferrer'; card.append(anchor); }
      if (reference.analysis) {
        const details = element('details', 'evidence-details');
        details.append(element('summary', '', 'Observaciones y evidencia'));
        const observations = element('ul', 'observation-list');
        for (const observation of reference.analysis.observations || []) {
          const item = element('li');
          item.append(element('strong', '', `${observation.attribute}: `), document.createTextNode(observation.value || ''));
          if (observation.start_seconds !== null && observation.start_seconds !== undefined) item.append(document.createTextNode(` · ${formatNumber(observation.start_seconds)} s`));
          if (observation.evidence) item.append(element('p', '', observation.evidence));
          observations.append(item);
        }
        details.append(observations);
        if (reference.analysis.unknowns?.length) details.append(element('p', 'unknowns', `Sin observar: ${reference.analysis.unknowns.join(' · ')}`));
        card.append(details);
      }
      list.append(card);
    }
  }
  function metricCell(value) { return element('td', '', formatNumber(value)); }
  function renderMetrics() {
    const snapshots = normalizeSnapshots();
    if (!isFresh('metrics', snapshots)) return;
    const body = $('metrics-body');
    body.replaceChildren();
    $('metrics-empty').replaceChildren();
    if (!snapshots.length) { $('metrics-empty').append(emptyState('Los resultados necesitan tiempo.', 'Las publicaciones se observarán a 1, 6, 24 y 72 horas, y a los 7 días. Los valores ausentes no se convierten en cero.', '▥')); return; }
    const titles = new Map((state.runs || []).map((run) => [run.id, run.title]));
    const ordered = [...snapshots].sort((a, b) => new Date(b.observed_at) - new Date(a.observed_at));
    for (const item of ordered.slice(0, 100)) {
      const row = element('tr');
      const identity = element('td', '', titles.get(item.original_id) || `Pieza ${String(item.original_id || '').slice(0, 8)}`);
      identity.append(element('small', '', item.platform || 'Sin plataforma'));
      if (item.simulated) identity.append(badge('SIMULADO', 'demo'));
      const age = (new Date(item.observed_at) - new Date(item.published_at)) / 3600000;
      const window = element('td', '', Number(item.target_hours) === 168 ? '7 días' : `${item.target_hours ?? '—'} h`);
      if (Number(item.target_hours) === 168 && Number.isFinite(age) && Math.abs(age - 168) > 12) window.append(element('small', '', 'Fuera de ventana'));
      const retention = numeric(item.duration_seconds) > 0 && numeric(item.average_watch_seconds) !== null ? Number(item.average_watch_seconds) * 100 / Number(item.duration_seconds) : null;
      const retentionCell = element('td', '', retention === null ? '—' : `${formatNumber(retention)} %`);
      row.append(identity, window, element('td', '', formatDate(item.observed_at)), metricCell(item.reach), metricCell(item.shares), metricCell(item.views), retentionCell);
      if (item.missing_reasons && Object.keys(item.missing_reasons).length) row.title = Object.entries(item.missing_reasons).map(([key, reason]) => `${key}: ${reason}`).join('\n');
      body.append(row);
    }
  }
  function renderExperiments() {
    const data = state.experiments || {};
    if (!isFresh('experiments', data)) return;
    const container = $('experiment-results');
    container.replaceChildren();
    const groups = Array.isArray(data) ? data : Array.isArray(data.groups) ? data.groups : data.by_platform ? Object.entries(data.by_platform).map(([key, value]) => ({ platform: key, ...value })) : Object.keys(data).length ? [data] : [];
    if (!groups.length) { container.append(emptyState('La primera etapa es calibrar.', 'Todavía no hay una comparación suficiente para declarar una apertura ganadora.', '↗')); return; }
    for (const group of groups) {
      const box = element('div', 'experiment-block');
      if (group.platform) box.append(element('h3', '', `${group.platform}${group.account_id ? ` · ${group.account_id}` : ''}`));
      if (group.simulated) box.append(badge('SIMULADO', 'demo'));
      const status = group.decision || group.status || 'inconclusive';
      const summary = group.message || group.summary || metricsLabels[status] || 'Se mantiene la experimentación hasta reunir evidencia suficiente.';
      box.append(element('p', 'experiment-summary', typeof summary === 'string' ? summary : 'Resultados en evaluación.'));
      const details = element('div', 'experiment-details');
      for (const arm of ['A', 'B']) {
        const values = group.arms?.[arm];
        if (!values) continue;
        const cell = element('div', '', `Apertura ${arm} · ${formatNumber(values.assigned)} asignadas`);
        cell.append(element('strong', '', formatNumber(values.shares_per_1000_reached)), element('span', '', `compartidos / 1.000 · ${formatNumber((numeric(values.coverage) || 0) * 100)} % con datos`));
        details.append(cell);
      }
      const lift = numeric(group.lift ?? group.relative_lift ?? group.relative_improvement);
      if (lift !== null) { const cell = element('div', '', 'Cambio estimado'); cell.append(element('strong', '', `${formatNumber(lift * 100)} %`)); details.append(cell); }
      const assigned = group.assigned_count ?? group.total_assigned ?? group.n;
      if (assigned !== undefined && typeof assigned === 'number') { const cell = element('div', '', 'Piezas asignadas'); cell.append(element('strong', '', formatNumber(assigned))); details.append(cell); }
      if (Array.isArray(group.bootstrap_95_interval)) {
        const cell = element('div', '', 'Intervalo de mejora · 95%');
        cell.append(element('strong', '', group.bootstrap_95_interval.map((value) => `${formatNumber(Number(value) * 100)} %`).join(' a ')));
        details.append(cell);
      }
      if (details.children.length) box.append(details);
      if (Array.isArray(group.reasons) && group.reasons.length) {
        const reasons = element('ul', 'principles');
        group.reasons.forEach((reason) => {
          let label = metricsLabels[reason];
          if (!label && reason.startsWith('insufficient_assignments_')) label = `La apertura ${reason.slice(-1)} necesita al menos 20 piezas asignadas.`;
          if (!label && reason.startsWith('insufficient_coverage_')) label = `La apertura ${reason.slice(-1)} tiene menos del 80% de datos evaluables.`;
          if (!label && reason.startsWith('retention_unverifiable_')) label = `La retención de la apertura ${reason.slice(-1)} todavía no se puede verificar.`;
          reasons.append(element('li', '', label || reason));
        });
        box.append(reasons);
      }
      container.append(box);
    }
  }
  function renderPublications() {
    const publications = state.publications || [];
    if (!isFresh('publications', publications)) return;
    const container = $('publication-list');
    container.replaceChildren();
    if (!publications.length) { container.append(emptyState('Todavía no hay publicaciones.', 'Las piezas aprobadas aparecerán aquí cuando su publicación se confirme.')); return; }
    for (const item of publications) {
      const row = element('div', 'recent-row');
      const main = element('div', 'row-main');
      main.append(element('strong', '', `${item.platform || 'Plataforma'} · ${item.account_id || 'Cuenta local'}`), element('small', '', `${formatDate(item.published_at)} · Pieza ${String(item.original_id || '').slice(0, 8)}`));
      row.append(main, statusBadge(item.status));
      if (item.platform === 'demo') row.append(badge('SIMULADO', 'demo'));
      container.append(row);
    }
  }
  function renderLearning() {
    const learned = state.learning || {};
    if (!isFresh('learning', learned)) return;
    const container = $('learning-insights');
    container.replaceChildren();
    const report = learned.pattern_report || {};
    const hypotheses = Array.isArray(report.hypotheses) ? report.hypotheses : [];
    const features = Array.isArray(report.features) ? report.features : [];
    const recommendations = Array.isArray(learned.recommendations) ? learned.recommendations : [];
    const references = new Map((state.references || []).map((item) => [item.id, item]));
    if (!hypotheses.length && !features.length) container.append(emptyState('Primero, observar.', 'Las hipótesis aparecerán cuando haya referencias analizadas con evidencia suficiente.', '⌕'));
    for (const item of hypotheses.slice(0, 3)) {
      const box = element('article', 'learning-item');
      box.append(badge('HIPÓTESIS POR PROBAR', 'green'), element('p', '', item.hypothesis));
      const count = numeric(item.observed_count);
      box.append(element('span', 'learning-count', `${formatNumber(count)} referencias · ${item.evidence_strength === 'repeated_observation' ? 'Observación repetida' : 'Muestra acotada'}`));
      const sourceIds = new Set(item.reference_ids || []);
      const examples = features.flatMap((feature) => feature.evidence || []).filter((evidence) => sourceIds.has(evidence.reference_id));
      const seen = new Set();
      for (const evidence of examples) {
        const key = `${evidence.reference_id}:${evidence.evidence}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const evidenceBox = element('div', 'learning-evidence');
        evidenceBox.append(element('p', '', evidence.evidence || 'Observación registrada'));
        const reference = references.get(evidence.reference_id);
        const origin = safeLink(reference?.url);
        const label = `${reference?.creator && reference.creator !== 'unknown' ? reference.creator : 'Referencia observada'}${numeric(evidence.start_seconds) !== null ? ` · ${formatNumber(evidence.start_seconds)} s` : ''}`;
        if (origin) { const link = element('a', '', `${label} ↗`); link.href = origin; link.target = '_blank'; link.rel = 'noopener noreferrer'; evidenceBox.append(link); }
        else evidenceBox.append(element('span', 'learning-count', label));
        box.append(evidenceBox);
        if (seen.size >= 2) break;
      }
      container.append(box);
    }
    if (features.length) {
      const details = element('details', 'evidence-details');
      details.append(element('summary', '', `Rasgos observados · ${formatNumber(report.coverage?.analyzed)} referencias analizadas`));
      const list = element('ul', 'learning-features');
      for (const feature of features.slice(0, 6)) {
        const item = element('li', '', `${feature.attribute}: ${feature.value}`);
        item.append(element('span', '', `${formatNumber(feature.count)} de ${formatNumber(feature.observed_reference_count)} referencias con ese atributo observado`));
        list.append(item);
      }
      details.append(list);
      container.append(details);
    }
    for (const recommendation of recommendations.slice(0, 2)) {
      if (recommendation.message) container.append(element('p', 'learning-recommendation', recommendation.message));
    }
    const highPerformers = (learned.high_performers || []).filter((item) => !item.simulated);
    if (highPerformers.length) {
      const details = element('details', 'evidence-details');
      details.append(element('summary', '', `${highPerformers.length} piezas con alto rendimiento relativo`));
      const list = element('ul', 'learning-features');
      const titles = new Map((state.runs || []).map((run) => [run.id, run.title]));
      for (const item of highPerformers.slice(0, 5)) {
        list.append(element('li', '', `${titles.get(item.original_id) || 'Pieza medida'} · ${formatNumber(item.reach_multiple)} veces el alcance mediano de referencia`));
      }
      details.append(list);
      container.append(details);
    }
    if (features.length || hypotheses.length) container.append(element('p', 'learning-footnote', 'Estas frecuencias describen la muestra recolectada. No prueban causalidad ni predicen popularidad en toda la plataforma.'));
  }
  function renderFollowers() {
    const groups = (state.metrics_summary?.followers?.groups || []).filter((item) => !item.simulated);
    setText('followers-change', '—');
    if (groups.length !== 1) {
      setText('followers-context', groups.length > 1 ? 'Hay varias cuentas o definiciones de métricas. No se combinan sus cambios en un único indicador.' : 'Todavía faltan dos observaciones comparables de una cuenta real.');
      return;
    }
    const group = groups[0];
    const delta = numeric(group.delta_7d);
    const current = numeric(group.current_followers);
    const previous = numeric(group.previous_followers);
    if (group.status === 'observed' && delta !== null && current !== null && previous !== null) {
      setText('followers-change', `${delta > 0 ? '+' : ''}${formatNumber(delta)}`);
      const publicationCount = numeric(group.observed_publications_in_window);
      setText('followers-context', `${group.platform} · ${group.account_id}: ${formatNumber(previous)} → ${formatNumber(current)} seguidores.${publicationCount !== null ? ` ${formatNumber(publicationCount)} publicaciones observadas en la ventana.` : ''}`);
      return;
    }
    const reasons = {
      missing_latest_followers: 'La última lectura no contiene el total de seguidores.',
      missing_seven_day_observation: 'Falta una lectura comparable de hace siete días.',
      conflicting_latest_counts: 'Las últimas lecturas de seguidores son contradictorias.',
    };
    setText('followers-context', `${group.platform} · ${group.account_id}. ${reasons[group.reason] || 'Todavía no hay dos lecturas comparables.'}`);
  }
  function renderSettings() {
    const config = state.settings || {};
    if (isFresh('settings', { config, mode: state.mode })) {
      const rows = [ ['Modo', state.mode === 'demo' ? 'Prueba local' : 'Conectado a proveedores'], ['Presupuesto mensual', formatMoney(config.monthly_budget)], ['Límite por candidato', formatMoney(config.candidate_budget)], ['Meta mensual', `${formatNumber(config.monthly_originals)} originales`], ['Publicación automática', config.publishing_enabled ? 'Habilitada' : 'Deshabilitada'], ['Programación autónoma', config.automation_enabled ? 'Habilitada' : 'Deshabilitada'], ['Audiencia', 'Español · LATAM'], ['Mezcla editorial', '50% amplio / 50% irreverente'] ];
      const list = $('settings-list');
      list.replaceChildren();
      rows.forEach(([label, value]) => { const row = element('div'); row.append(element('dt', '', label), element('dd', '', value)); list.append(row); });
    }
    const capabilities = Array.isArray(state.capabilities) ? state.capabilities : Object.entries(state.capabilities || {}).map(([name, value]) => typeof value === 'object' ? { name, ...value } : { name, available: Boolean(value) });
    if (!isFresh('capabilities', capabilities)) return;
    const list = $('capabilities-list');
    list.replaceChildren();
    if (!capabilities.length) { list.append(emptyState('Comprobando conexiones.', 'Las capacidades aparecerán cuando el servicio entregue su estado.')); return; }
    for (const capability of capabilities) {
      const box = element('article', 'capability');
      const title = element('div', 'capability-title');
      title.append(element('strong', '', capability.name), badge(capability.available ? 'DISPONIBLE' : 'PENDIENTE', capability.available ? 'green' : 'neutral'));
      box.append(title, element('p', '', capability.detail || (capability.available ? 'Lista para usar.' : 'Requiere configuración.')));
      list.append(box);
    }
  }
  function render() {
    const demo = state.mode === 'demo';
    $('demo-notice').hidden = !demo;
    $('paused-notice').hidden = !state.paused;
    $('mode-badge').className = `badge badge-${demo ? 'demo' : 'green'}`;
    setText('mode-badge', demo ? 'MODO DE PRUEBA' : 'MODO CONECTADO');
    setText('pause-button', state.paused ? 'Reanudar fábrica' : 'Pausar fábrica');
    $('pause-button').setAttribute('aria-pressed', String(Boolean(state.paused)));
    $('create-button').disabled = Boolean(state.paused);
    renderBudget(); renderStats(); renderRecent(); renderProduction(); renderReferences();
    renderMetrics(); renderExperiments(); renderLearning(); renderFollowers(); renderPublications(); renderSettings();
  }
  async function refresh() {
    if (loading) return;
    loading = true;
    try {
      const next = await request('/api/state');
      if (!next || typeof next !== 'object') throw new Error('El servicio no devolvió un estado válido.');
      state = next;
      render();
      feedbackEditors.forEach((editor) => { if (editor.node.isConnected) editor.refresh(); });
      $('error-notice').hidden = true;
      setText('connection-state', 'Actualizado');
      $('connection-state').classList.add('connected');
      setText('last-updated', `Actualizado ${dates.format(new Date())}`);
    } catch (error) {
      setText('error-notice', errorMessage(error));
      $('error-notice').hidden = false;
      setText('connection-state', 'Sin conexión');
      $('connection-state').classList.remove('connected');
    } finally { loading = false; }
  }

  document.querySelectorAll('[data-view]').forEach((node) => node.addEventListener('click', () => openView(node.dataset.view)));
  $('catalog-prev').addEventListener('click', () => loadCatalog(Math.max(0, catalogOffset - 20)));
  $('catalog-next').addEventListener('click', () => loadCatalog(catalogOffset + 20));
  document.querySelectorAll('[data-open]').forEach((node) => node.addEventListener('click', () => { openView(node.dataset.open); $('main').focus({ preventScroll: true }); window.scrollTo({ top: 0, behavior: 'smooth' }); }));
  window.addEventListener('hashchange', () => openView(location.hash.slice(1), false));
  $('refresh-button').addEventListener('click', () => action($('refresh-button'), async () => {}));
  $('pause-button').addEventListener('click', () => action($('pause-button'), async () => {
    await request('/api/control', { method: 'POST', body: JSON.stringify({ paused: !state?.paused }) });
    notify(state?.paused ? 'Fábrica reanudada.' : 'Fábrica en pausa.');
  }));
  $('create-form').addEventListener('submit', (event) => {
    event.preventDefault();
    action($('create-button'), async () => {
      const topic = $('topic').value.trim();
      await request('/api/runs', { method: 'POST', body: JSON.stringify(topic ? { topic } : {}) });
      $('topic').value = '';
      notify('La idea entró a producción. Podés seguir su recorrido.');
      openView('production');
    });
  });
  $('reference-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const button = event.currentTarget.querySelector('button[type="submit"]');
    action(button, async () => {
      const url = $('reference-url').value.trim();
      const mediaPath = $('reference-path').value.trim();
      if (!url) throw new Error('Agregá el enlace de origen de la referencia.');
      if (mediaPath && !$('reference-authorized').checked) throw new Error('Confirmá que el archivo está disponible para el análisis previsto.');
      const payload = { url, creator: $('reference-creator').value.trim(), caption: $('reference-caption').value.trim(), authorized: $('reference-authorized').checked };
      if (mediaPath) payload.media_path = mediaPath;
      await request('/api/references', { method: 'POST', body: JSON.stringify(payload) });
      $('reference-form').reset();
      notify('Referencia agregada a la biblioteca.');
    });
  });
  $('discover-button').addEventListener('click', () => action($('discover-button'), async () => {
    await request('/api/references/discover', { method: 'POST' });
    notify('Búsqueda de referencias iniciada.');
  }));
  document.querySelectorAll('[data-filter]').forEach((node) => node.addEventListener('click', () => {
    filter = node.dataset.filter;
    document.querySelectorAll('[data-filter]').forEach((button) => { button.classList.toggle('active', button === node); button.setAttribute('aria-pressed', String(button === node)); });
    if (state) renderProduction();
  }));
  $('run-search').addEventListener('input', () => { if (state) renderProduction(); });
  $('token-form').addEventListener('submit', (event) => {
    event.preventDefault();
    try { sessionStorage.setItem('factory-token', $('admin-token').value.trim()); $('admin-token').value = ''; notify('Token guardado para esta sesión.'); refresh(); }
    catch { notify('El navegador no permite guardar el token para esta sesión.', true); }
  });
  $('clear-token').addEventListener('click', () => { try { sessionStorage.removeItem('factory-token'); } catch { /* No stored value to remove. */ } $('admin-token').value = ''; notify('Token olvidado.'); refresh(); });
  window.addEventListener('beforeunload', () => blobUrls.forEach((url) => URL.revokeObjectURL(url)));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  openView(location.hash.slice(1), false);
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
})();
