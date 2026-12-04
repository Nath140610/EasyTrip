window.addEventListener('load', () => window.setTimeout(() => document.body.classList.replace('is-loading', 'is-ready'), 325));

const date = document.querySelector('#date');
const fromInput = document.querySelector('#from');
const toInput = document.querySelector('#to');
const timeInput = document.querySelector('#time');
const container = document.querySelector('#itineraries');
const template = document.querySelector('#route-template');
const tripLoader = document.querySelector('#trip-loader');
const tripLoaderFill = document.querySelector('#trip-loader-fill');
const searchButton = document.querySelector('#search');
date.value = new Date().toISOString().slice(0, 10);

function renderSegment(parent, segment) {
  const item = document.createElement('div'); item.className = 'segment';
  const time = document.createElement('div'); time.className = 'segment-time'; time.innerHTML = `<b>${segment.time}</b><span>${segment.end}</span>`;
  const timeline = document.createElement('div'); timeline.className = 'timeline'; timeline.innerHTML = '<i></i>';
  const info = document.createElement('div'); info.className = 'segment-info';
  const heading = document.createElement('div'); const mode = document.createElement('strong'); mode.textContent = segment.mode;
  const company = document.createElement('span'); company.textContent = segment.company;
  const places = document.createElement('p'); places.textContent = `${segment.from} → ${segment.to}`;
  heading.append(mode, company); info.append(heading, places);
  const buy = document.createElement('div'); buy.className = 'segment-buy'; const cost = document.createElement('b'); cost.textContent = segment.cost;
  const note = document.createElement('p'); note.className = 'company-note'; const noteTitle = document.createElement('strong'); noteTitle.textContent = `Note ${segment.company}`;
  note.append(noteTitle, document.createTextNode(segment.note)); buy.append(cost, note); item.append(time, timeline, info, buy); parent.append(item);
}

function render(routes = null, errorMessage = '') {
  const from = fromInput.value.trim(); const to = toInput.value.trim(); const requested = timeInput.value || '20:00';
  const title = document.querySelector('.results-heading h2'); const context = document.querySelector('#result-context'); const count = document.querySelector('#count');
  container.replaceChildren();
  if (!from || !to) {
    title.textContent = 'Où souhaitez-vous aller ?'; context.textContent = 'Saisissez un départ et une arrivée pour rechercher vos itinéraires.'; count.textContent = 'Prêt à comparer vos options';
    const empty = document.createElement('div'); empty.className = 'empty-state'; empty.innerHTML = '<div>↗</div><h3>Votre prochain voyage commence ici</h3><p>Indiquez vos villes de départ et d’arrivée.</p>';
    container.append(empty); return;
  }
  title.replaceChildren(document.createTextNode(`${from} `), Object.assign(document.createElement('span'), { textContent: '→' }), document.createTextNode(` ${to}`));
  const day = new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'long' }).format(new Date(`${date.value}T12:00:00`));
  const liveResults = Array.isArray(routes) && routes.some(route => route.source === 'transitous' || route.source === 'osrm');
  const warnings = (routes && routes.warnings) || [];
  context.textContent = errorMessage || [liveResults
    ? `Horaires réels du ${day} à partir de ${requested} · prix FlixBus en direct, fourchettes officielles SNCF.`
    : `Aucun horaire réel trouvé pour le ${day} à partir de ${requested}.`, ...warnings].join(' — ');
  if (!routes) return;
  count.textContent = `${routes.length} trajet${routes.length > 1 ? 's' : ''} trouvé${routes.length > 1 ? 's' : ''}`;
  if (!routes.length) { const empty = document.createElement('div'); empty.className = 'empty-state'; empty.innerHTML = '<div>!</div><h3>Aucun trajet trouvé</h3><p>Essayez une autre heure, une autre date ou d’autres moyens de transport.</p>'; container.append(empty); return; }
  routes.forEach((route, index) => {
    const card = template.content.cloneNode(true); const routeCard = card.querySelector('.route-card'); const badge = card.querySelector('.badge'); badge.textContent = route.type; badge.classList.add(route.tone);
    card.querySelector('.start').textContent = route.start; card.querySelector('.end').textContent = route.end; card.querySelector('.from-place').textContent = from; card.querySelector('.to-place').textContent = to; card.querySelector('.duration').textContent = route.duration; card.querySelector('.price').textContent = route.price;
    const tickets = route.tickets?.length ? route.tickets : [{ seller: route.booking_name || 'le transporteur', url: route.booking_url || '#', price: route.price, labels: [route.type] }];
    const buyAll = card.querySelector('.buy-all'); buyAll.firstChild.textContent = tickets.length > 1 ? `Acheter les ${tickets.length} billets ` : `Acheter le billet sur ${tickets[0].seller} `;
    card.querySelector('.buy-total').textContent = route.price; buyAll.addEventListener('click', () => openCheckout(route, tickets));
    const segments = card.querySelector('.segments'); route.segments.forEach(segment => renderSegment(segments, segment)); const detail = card.querySelector('.route-detail');
    if (index !== 0) { detail.hidden = true; routeCard.classList.add('closed'); }
    card.querySelector('.details').addEventListener('click', () => { detail.hidden = !detail.hidden; routeCard.classList.toggle('closed', detail.hidden); }); container.append(card);
  });
}

const checkout = document.querySelector('#checkout');
function openCheckout(route, tickets) {
  const list = document.querySelector('#checkout-list'); list.replaceChildren();
  document.querySelector('#checkout-title').textContent = `${fromInput.value.trim()} → ${toInput.value.trim()} · ${route.start}`;
  document.querySelector('#checkout-hint').textContent = tickets.length > 1
    ? `Ce trajet demande ${tickets.length} billets chez ${tickets.length} vendeurs différents. Chaque site s’ouvre dans un onglet, prêt pour le paiement.`
    : `Le site de ${tickets[0].seller} s’ouvre dans un nouvel onglet sur ce trajet, prêt pour le paiement.`;
  tickets.forEach(ticket => {
    const item = document.createElement('li');
    const text = document.createElement('div'); const seller = document.createElement('strong'); seller.textContent = ticket.seller;
    text.append(seller); ticket.labels.forEach(label => { const line = document.createElement('small'); line.textContent = label; text.append(line); });
    const price = document.createElement('b'); price.textContent = ticket.price;
    const pay = Object.assign(document.createElement('a'), { href: ticket.url, target: '_blank', rel: 'noopener noreferrer', className: 'checkout-pay', textContent: `Payer sur ${ticket.seller}` });
    item.append(text, price, pay); list.append(item);
  });
  document.querySelector('#checkout-total').textContent = route.price;
  document.querySelector('#checkout-blocked').hidden = true;
  document.querySelector('#checkout-open-all').onclick = () => {
    // Un onglet par vendeur ; certains navigateurs n'autorisent qu'un onglet par clic.
    const opened = tickets.map(ticket => { const tab = window.open(ticket.url, '_blank'); if (tab) tab.opener = null; return tab; });
    if (tickets.length > 1 && opened.slice(1).some(tab => tab === null)) document.querySelector('#checkout-blocked').hidden = false;
  };
  checkout.showModal();
}
checkout.addEventListener('click', event => { if (event.target === checkout) checkout.close(); });

function parseAiRoutes(content) {
  const json = content.replace(/^```(?:json)?\s*|\s*```$/g, '').trim(); const routes = JSON.parse(json).routes;
  if (!Array.isArray(routes) || !routes.length) throw new Error('Aucun itinéraire exploitable n’a été généré.');
  return routes.slice(0, 3).map((route, index) => ({
    type: String(route.type || ['Meilleur compromis', 'Alternative', 'Autre option'][index]), tone: ['orange', 'dark', 'green'][index] || 'orange', start: String(route.start || '--:--'), end: String(route.end || '--:--'), duration: String(route.duration || 'Non précisée'), price: String(route.price || 'À confirmer'),
    segments: Array.isArray(route.segments) && route.segments.length ? route.segments.map(segment => ({ time: String(segment.time || '--:--'), end: String(segment.end || '--:--'), mode: String(segment.mode || 'Transport'), company: String(segment.company || 'À confirmer'), from: String(segment.from || fromInput.value.trim()), to: String(segment.to || toInput.value.trim()), cost: String(segment.cost || 'À confirmer'), note: 'Suggestion IA : vérifiez cette information auprès du transporteur avant de réserver.' })) : [{ time: String(route.start || '--:--'), end: String(route.end || '--:--'), mode: 'Transport', company: 'À confirmer', from: fromInput.value.trim(), to: toInput.value.trim(), cost: String(route.price || 'À confirmer'), note: 'Suggestion IA : vérifiez cette information auprès du transporteur avant de réserver.' }]
  }));
}

async function requestAiRoutes(from, to) {
  const transportModes = [...document.querySelectorAll('input[name="transport"]:checked')].map(input => input.value);
  const response = await fetch('/api/itineraries', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ from, to, date: date.value, time: timeInput.value || '20:00', transportModes }) });
  const data = await response.json(); if (!response.ok) throw new Error(data.error || 'La recherche est indisponible.');
  if (!Array.isArray(data.routes)) return parseAiRoutes(data.content);
  const routes = data.routes; routes.warnings = data.warnings || [];
  return routes;
}

const wait = milliseconds => new Promise(resolve => window.setTimeout(resolve, milliseconds));
async function searchTrip() {
  if (document.body.classList.contains('is-generating')) return;
  const from = fromInput.value.trim(); const to = toInput.value.trim(); if (!from || !to) { render(); return; }
  document.body.classList.add('is-generating'); searchButton.disabled = true; tripLoader.hidden = false; tripLoaderFill.style.transition = 'none'; tripLoaderFill.style.width = '0%';
  await new Promise(resolve => window.requestAnimationFrame(resolve)); tripLoaderFill.style.transition = 'width 500ms linear'; tripLoaderFill.style.width = '100%';
  const minimumLoadingTime = wait(500);
  let routes; let errorMessage = '';
  try { [routes] = await Promise.all([requestAiRoutes(from, to), minimumLoadingTime]); } catch (error) { await minimumLoadingTime; routes = []; errorMessage = error.message || 'La recherche est indisponible.'; }
  render(routes, errorMessage); tripLoader.hidden = true; searchButton.disabled = false; document.body.classList.remove('is-generating');
}

function swapCities() { [fromInput.value, toInput.value] = [toInput.value, fromInput.value]; }
searchButton.addEventListener('click', searchTrip); document.querySelector('.swap').addEventListener('click', () => { swapCities(); searchTrip(); });
[fromInput, toInput].forEach(input => input.addEventListener('keydown', event => { if (event.key === 'Enter') searchTrip(); }));
document.querySelectorAll('.trip-type button, .sort-tabs button').forEach(button => button.addEventListener('click', () => { button.parentElement.querySelectorAll('button').forEach(item => item.classList.remove('active', 'selected')); button.classList.add(button.closest('.sort-tabs') ? 'selected' : 'active'); }));
render();
