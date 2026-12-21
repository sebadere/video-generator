(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const diagram = $('stations');
  const stages = {
    research: ['Investigación', 'search', 'Analiza referencias, identifica patrones y reúne evidencia.'],
    script: ['Guion', 'script', 'Convierte una hipótesis en diálogo y storyboard.'],
    policy: ['Política', 'policy', 'Revisa el tema, la originalidad y los límites editoriales.'],
    production: ['Producción', 'production', 'Genera las escenas, las voces y el material del reel.'],
    montage: ['Edición', 'montage', 'Monta las escenas, mezcla las voces y sincroniza los subtítulos.'],
    quality: ['Crítica', 'quality', 'Evalúa el archivo terminado y devuelve las correcciones.'],
    publication: ['Publicación', 'publication', 'Entrega la pieza aprobada a la plataforma habilitada.'],
    metrics: ['Métricas', 'metrics', 'Registra alcance, compartidos y tiempo de visualización.'],
  };
  const names = Object.keys(stages);
  const incidentStatuses = new Set(['revision', 'blocked']);
  const stateLabel = {waiting: 'En espera', working: 'En curso', done: 'Completado', revision: 'Revisión', blocked: 'Bloqueado'};
  const statusLabel = {started: 'Inicio', completed: 'Completado', revision: 'Revisión', blocked: 'Bloqueado', info: 'Información'};
  const ns = 'http://www.w3.org/2000/svg';
  const timeFormat = new Intl.DateTimeFormat('es-AR', {timeZone:'America/Argentina/Buenos_Aires', hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const dateFormat = new Intl.DateTimeFormat('es-AR', {timeZone:'America/Argentina/Buenos_Aires',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
  const demoTitle = 'Se escuchó desde planta baja';
  const demoDuration = 48;
  const demoEvents = [
    [0, 'research', 'started', 'Busca referencias de parejas porteñas y cómo sostienen un silencio antes del remate.'],
    [3, 'research', 'completed', 'Elige una reacción cómplice como cierre y le entrega las referencias a Guion.'],
    [5, 'script', 'started', 'Nora reconoce desde la cama el grito de gol de Milo. Escribe el diálogo en cuatro intervenciones.'],
    [8, 'script', 'completed', 'Entrega el guion y el storyboard para revisión editorial.'],
    [10, 'policy', 'started', 'Comprueba la originalidad de los personajes, el tema y el lenguaje del guion.'],
    [13, 'policy', 'completed', 'Aprueba el guion sobre la pareja en Caballito. Producción recibe el storyboard.'],
    [15, 'production', 'started', 'Prepara la entrada de Milo con los botines y la reacción de Nora.'],
    [18, 'production', 'completed', 'Entrega las tomas y las pistas de voz a Edición.'],
    [20, 'montage', 'started', 'Monta el diálogo, sincroniza los subtítulos y mezcla el sonido del departamento.'],
    [23, 'montage', 'completed', 'Entrega el primer corte a Crítica.'],
    [25, 'quality', 'started', 'Escucha las tres intervenciones de Nora y compara las voces entre planos.'],
    [28, 'quality', 'revision', 'La última frase cambia de voz. Devuelve el reel a Edición para recuperar la toma original.', 'montage'],
    [32, 'montage', 'started', 'Recupera el «Dale, boludo» de Nora y deja que el gesto de la mano cierre la escena.'],
    [36, 'montage', 'completed', 'Exporta la segunda versión y se la devuelve a Crítica.'],
    [39, 'quality', 'started', 'Revisa de nuevo el timbre, el final de las frases y la sincronía de los subtítulos.'],
    [44, 'quality', 'completed', 'Aprueba la versión corregida. El reel queda listo para revisar en la galería.'],
  ].map(([second, stage, status, message, to], index) => ({id:index + 1, second, stage, status, message, to}));
  const sim = {elapsed:0, started:performance.now(), playing:true, count:0};
  const real = {events:[], active:[], cursor:null, mode:null, paused:false, loading:true, offline:false, forbidden:false, titleList:'', updated:null, run:null, manualRun:false};
  let source = 'sim';
  let pin = null;
  let pollTimer = null;
  let request = null;
  let sourceEpoch = 0;
  let wireStates = {};
  let handoff = null;

  function textElement(tag, text, css) {
    const element = document.createElement(tag);
    element.textContent = text;
    if (css) element.className = css;
    return element;
  }
  function icon(id) {
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '#i-' + id);
    svg.append(use);
    return svg;
  }
  function clockSpan(seconds) {
    const n = Math.floor(Math.max(0, seconds));
    return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
  }
  function stageName(stage) { return stages[stage]?.[0] || 'Fábrica'; }
  function setChip(text, tone) {
    $('map-status').textContent = text;
    $('map-status').dataset.tone = tone;
  }
  function setNote(message, auth = false) {
    const box = $('connection-note');
    box.hidden = !message;
    if (box.dataset.message === message) return;
    box.dataset.message = message;
    box.textContent = message;
    if (auth) {
      const link = textElement('a', 'Abrir configuración');
      link.href = '/dashboard#settings';
      box.append(' ', link);
    }
  }
  for (const [stage, [name, symbol]] of Object.entries(stages)) {
    const station = document.createElement('button');
    station.type = 'button';
    station.className = 'station';
    station.dataset.stage = stage;
    station.dataset.state = 'waiting';
    station.setAttribute('aria-pressed', 'false');
    const image = icon(symbol);
    image.classList.add('station-icon');
    const status = textElement('span', '', 'station-status');
    status.append(textElement('i', '', 'dot'), textElement('span', 'En espera'));
    station.append(image, textElement('span', name, 'station-name'), status);
    station.addEventListener('click', () => {
      pin = pin === stage ? null : stage;
      render();
    });
    diagram.append(station);
  }
  const stations = Object.fromEntries(Array.from(diagram.children, button => [button.dataset.stage, button]));

  function redrawWires() {
    const group = $('wires').querySelector('g');
    const canvas = $('wires').getBoundingClientRect();
    if (!canvas.width || !canvas.height) return;
    const fragment = document.createDocumentFragment();
    for (let index = 1; index < names.length; index++) {
      let from = names[index - 1];
      let to = names[index];
      const returning = handoff?.[0] === to && handoff[1] === from;
      if (returning) [from, to] = [to, from];
      const a = stations[from].getBoundingClientRect(), b = stations[to].getBoundingClientRect();
      const ax = a.left + a.width / 2, ay = a.top + a.height / 2;
      const bx = b.left + b.width / 2, by = b.top + b.height / 2;
      const horizontal = Math.abs(bx - ax) > Math.abs(by - ay);
      const dx = horizontal ? Math.sign(bx - ax) : 0, dy = horizontal ? 0 : Math.sign(by - ay);
      const line = document.createElementNS(ns, 'line');
      line.setAttribute('x1', ax + dx * (a.width / 2 + 1) - canvas.left);
      line.setAttribute('y1', ay + dy * (a.height / 2 + 1) - canvas.top);
      line.setAttribute('x2', bx - dx * (b.width / 2 + 3) - canvas.left);
      line.setAttribute('y2', by - dy * (b.height / 2 + 3) - canvas.top);
      const current = handoff?.[0] === from && handoff[1] === to;
      let color = 'wait';
      if (current) color = returning ? 'revision' : 'now';
      else if (wireStates[from] === 'done' && wireStates[to] !== 'waiting') color = 'done';
      line.setAttribute('class', 'wire ' + color);
      line.setAttribute('marker-end', 'url(#arrow-' + color + ')');
      fragment.append(line);
    }
    group.replaceChildren(fragment);
  }
  function showStations(states) {
    wireStates = states;
    for (const stage of names) {
      const el = stations[stage], state = states[stage] || 'waiting';
      el.dataset.state = state === 'blocked' ? 'revision' : state;
      el.querySelector('.station-status span').textContent = stateLabel[state];
      el.setAttribute('aria-label', stageName(stage) + ', ' + stateLabel[state] + '. Ver detalle');
      el.setAttribute('aria-pressed', String(pin === stage));
    }
    redrawWires();
  }
  function updateRuns() {
    const all = new Map();
    for (const item of [...real.active, ...real.events.slice().reverse()]) {
      if (item.run_id && !all.has(item.run_id)) all.set(item.run_id, item.title || 'Reel ' + item.run_id.slice(0, 8));
    }
    if (!all.has(real.run) || (!real.manualRun && !real.offline && !real.forbidden)) real.run = real.active[0]?.run_id || all.keys().next().value || null;
    const signature = JSON.stringify([...all]);
    if (signature !== real.titleList) {
      $('run-select').replaceChildren(...Array.from(all, ([value, title]) => new Option(title, value)));
      real.titleList = signature;
    }
    $('run-select').value = real.run || '';
    $('run-select').hidden = $('run-label').hidden = all.size < 2;
    return all.get(real.run);
  }
  function renderLog(events, isDemo) {
    const container = $('event-log');
    const signature = [source, real.run, events.length, events[0]?.id, events.at(-1)?.id].join('/');
    if (container.dataset.signature === signature) return;
    container.dataset.signature = signature;
    const rows = document.createDocumentFragment();
    for (const event of events.slice(-100).reverse()) {
      const row = document.createElement('tr');
      const date = isDemo ? null : new Date(event.at);
      const time = textElement('td', isDemo ? '+' + clockSpan(event.second) : timeFormat.format(date));
      if (date) time.title = dateFormat.format(date);
      const status = textElement('span', '', 'event-type');
      status.dataset.status = event.status;
      status.title = statusLabel[event.status] || '';
      status.setAttribute('aria-hidden', 'true');
      const message = document.createElement('td');
      message.append(status, textElement('span', (statusLabel[event.status] || 'Evento') + '. ', 'sr-only'), document.createTextNode(event.message));
      row.append(time, textElement('td', stageName(event.stage)), message);
      rows.append(row);
    }
    container.replaceChildren(rows);
    $('log-count').textContent = String(events.length) + (events.length === 1 ? ' evento' : ' eventos');
  }
  function render() {
    const isDemo = source === 'sim';
    let events, active, since, title;
    const total = sim.playing ? Math.min(demoDuration, sim.elapsed + (performance.now() - sim.started) / 1000) : sim.elapsed;
    let ended = false;
    if (isDemo) {
      ended = total >= demoDuration;
      events = demoEvents.filter(item => item.second <= total);
      active = events.at(-1)?.status === 'started' ? events.at(-1).stage : null;
      title = demoTitle;
      $('run-select').hidden = $('run-label').hidden = true;
      setChip(ended ? 'Finalizada' : sim.playing ? 'Simulando' : 'En pausa', !sim.playing ? 'waiting' : 'on');
      $('reel-context').textContent = 'Nora y Milo · Caballito';
      $('mode-caption').textContent = 'Seguí el recorrido de un reel de prueba entre los agentes.';
      setNote('');
    } else {
      title = updateRuns();
      const activeItem = real.active.find(item => item.run_id === real.run);
      active = activeItem?.stage;
      since = activeItem?.since;
      events = real.events.filter(item => item.run_id === real.run);
      const disconnected = real.offline || real.forbidden;
      let status = 'En espera';
      if (real.loading) status = 'Conectando';
      else if (disconnected) status = 'Sin conexión';
      else if (real.paused) status = 'Fábrica en pausa';
      else if (real.active.length) status = 'En actividad';
      setChip(status, disconnected || real.paused ? 'warning' : real.active.length ? 'on' : 'waiting');
      $('reel-context').textContent = disconnected && title ? 'Última actividad conocida' : active ? 'Trabajo en curso' : title ? 'Última actividad registrada' : 'A la espera de un trabajo';
      $('mode-caption').textContent = real.mode === 'demo' ? 'Actividad registrada por la fábrica en su entorno de prueba.' : 'Actividad registrada por la fábrica, actualizada en tiempo real.';
      const summary = real.updated ? 'Última lectura · ' + timeFormat.format(real.updated) : 'Esperando la primera lectura';
      $('real-summary').textContent = summary + (real.mode === 'demo' ? ' · Entorno de prueba' : '');
      if (real.forbidden) setNote('La fábrica requiere el token del panel.', true);
      else if (real.offline) setNote(real.updated ? 'Se perdió la conexión. Reintentando con la última lectura en pantalla.' : 'No se pudo conectar con la fábrica. Reintentando…');
      else setNote('');
      if (disconnected) active = null;
    }
    $('reel-title').textContent = title || (real.loading ? 'Conectando…' : 'Sin reel en foco');
    $('reel-art').hidden = !isDemo;
    $('sim-player').hidden = !isDemo;
    $('real-summary').hidden = isDemo;
    const states = Object.fromEntries(names.map(stage => [stage, 'waiting']));
    for (const event of events) {
      if (!(event.stage in stages)) continue;
      if (event.status === 'completed') states[event.stage] = 'done';
      if (incidentStatuses.has(event.status)) states[event.stage] = event.status;
      if (event.status === 'started') states[event.stage] = 'waiting';
    }
    if (active && active in stages) states[active] = 'working';
    const last = events.at(-1);
    const focus = pin || active || last?.stage;
    const current = events.findLast(item => item.stage === focus);
    // Connecting lines follow recorded work even when inspecting a different station.
    handoff = null;
    if (last && names.includes(last.stage)) {
      if (last.to) {
        handoff = [last.stage, last.to];
      } else {
        const previous = events.findLast(item => item.id < last.id && item.stage !== last.stage);
        if (previous && names.includes(previous.stage)) handoff = [previous.stage, last.stage];
      }
    }
    const passive = !pin && !active && !last;
    $('focus-label').textContent = pin ? 'Agente seleccionado' : active ? 'Agente actual' : 'Último movimiento';
    $('focus-icon').setAttribute('href', '#i-' + (stages[focus]?.[1] || 'signal'));
    $('agent-name').textContent = passive ? 'En espera' : stageName(focus);
    $('follow').hidden = !pin;
    $('event-message').textContent = current?.message || (pin ? stages[pin][2] : active ? 'Trabajo en curso desde ' + dateFormat.format(new Date(since)) + '.' : real.offline || real.forbidden ? 'Esperando una lectura de la fábrica.' : 'Los movimientos van a aparecer cuando trabaje un agente.');
    $('handoff').hidden = !handoff || Boolean(pin && !handoff.includes(pin));
    $('handoff').textContent = handoff ? stageName(handoff[0]) + ' → ' + stageName(handoff[1]) : '';
    showStations(states);
    $('log-time').textContent = isDemo ? 'Tiempo' : 'Hora (ART)';
    renderLog(events, isDemo);
    $('log-empty').hidden = events.length > 0;
    $('log-empty').textContent = real.loading ? 'Leyendo la bitácora…' : real.offline || real.forbidden ? 'Esperando acceso al historial.' : 'Todavía no hay movimientos registrados para este reel.';
    document.body.dataset.playing = String(isDemo ? sim.playing && !ended : !real.offline && !real.forbidden && !!active);
    const announcement = [title, active ? stageName(active) : '', last?.message].filter(Boolean).join('. ');
    if ($('announcement').textContent !== announcement) $('announcement').textContent = announcement;
  }
  function updatePlayer() {
    if (source !== 'sim') return;
    const t = sim.playing ? Math.min(demoDuration, sim.elapsed + (performance.now() - sim.started) / 1000) : sim.elapsed;
    const ended = t >= demoDuration;
    if (ended && sim.playing) { sim.elapsed = demoDuration; sim.playing = false; render(); }
    $('demo-progress').value = t / demoDuration * 100;
    $('demo-timer').textContent = clockSpan(t) + ' / ' + clockSpan(demoDuration);
    const label = ended ? 'Repetir' : sim.playing ? 'Pausar' : 'Reanudar';
    $('play-label').textContent = label;
    $('play-icon').setAttribute('href', '#i-' + (sim.playing ? 'pause' : 'play'));
    const count = demoEvents.filter(e => e.second <= t).length;
    if (count !== sim.count) { sim.count = count; render(); }
  }
  function restart() {
    Object.assign(sim, {elapsed:0, started:performance.now(), playing:true, count:0});
    pin = null;
    updatePlayer();
  }
  function pauseSim() {
    if (!sim.playing) return;
    sim.elapsed = Math.min(demoDuration, sim.elapsed + (performance.now() - sim.started) / 1000);
    sim.playing = false;
  }
  $('toggle-play').addEventListener('click', () => {
    if (sim.elapsed >= demoDuration) { restart(); return; }
    if (sim.playing) pauseSim();
    else { sim.started = performance.now(); sim.playing = true; }
    updatePlayer();
    render();
  });
  $('restart').addEventListener('click', restart);
  $('follow').addEventListener('click', () => { pin = null; render(); });
  $('run-select').addEventListener('change', event => {
    real.run = event.target.value;
    real.manualRun = true;
    pin = null;
    render();
  });
  async function poll(epoch) {
    if (epoch !== sourceEpoch || source !== 'real') return;
    request = new AbortController();
    const controller = request;
    let delay = 2000;
    const deadline = window.setTimeout(() => controller.abort(), 9000);
    try {
      const headers = {Accept:'application/json'};
      let token;
      try { token = sessionStorage.getItem('factory-token'); } catch { /* Session storage is optional. */ }
      if (token) headers['X-Factory-Token'] = token;
      const url = new URL('/api/live/events', location.href);
      url.searchParams.set('limit', '80');
      if (real.cursor !== null) url.searchParams.set('after', String(real.cursor));
      const res = await fetch(url, {signal:controller.signal, cache:'no-store', headers});
      if (epoch !== sourceEpoch) return;
      if (!res.ok) {
        real.forbidden = res.status === 401 || res.status === 403;
        throw new Error('No se pudo leer el monitor');
      }
      const data = await res.json();
      if (epoch !== sourceEpoch) return;
      if (!Array.isArray(data.events) || !Array.isArray(data.active) || !Number.isSafeInteger(data.cursor)) throw new Error('Respuesta incompleta');
      const fresh = data.events.filter(event => real.cursor === null || event.id > real.cursor);
      real.events = real.events.concat(fresh).slice(-600);
      Object.assign(real, {active:data.active, cursor:data.cursor, mode:data.mode, paused:data.paused, forbidden:false, offline:false, updated:new Date()});
      if (data.has_more && fresh.length) delay = 0;
    } catch {
      if (epoch !== sourceEpoch) return;
      real.active = [];
      real.offline = !real.forbidden;
      delay = real.forbidden ? 8000 : 4000;
    } finally {
      clearTimeout(deadline);
      if (epoch === sourceEpoch && source === 'real') {
        real.loading = false;
        render();
        pollTimer = setTimeout(() => poll(epoch), delay);
      }
    }
  }
  function choose(next) {
    if (source === next) return;
    const epoch = ++sourceEpoch;
    clearTimeout(pollTimer);
    if (request) request.abort();
    if (next === 'real') pauseSim();
    source = next;
    pin = null;
    $('mode-real').setAttribute('aria-pressed', String(source === 'real'));
    $('mode-sim').setAttribute('aria-pressed', String(source === 'sim'));
    if (source === 'real') {
      real.loading = true;
      render();
      poll(epoch);
    } else {
      updatePlayer();
      render();
    }
  }
  $('mode-real').addEventListener('click', () => choose('real'));
  $('mode-sim').addEventListener('click', () => choose('sim'));
  const batch = new URLSearchParams(location.search).get('batch');
  if (batch && /^[a-z0-9][a-z0-9_-]{0,79}$/.test(batch)) {
    $('back-link').href = '/batches/' + encodeURIComponent(batch);
    $('back-label').textContent = 'Volver a la tanda';
  }
  new ResizeObserver(redrawWires).observe(diagram);
  function updateClock() { $('wall-clock').textContent = timeFormat.format(new Date()); }
  updateClock();
  render();
  updatePlayer();
  setInterval(updateClock, 1000);
  setInterval(updatePlayer, 225);
})();
