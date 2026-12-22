const $ = selector => document.querySelector(selector);
const form = $('#recherche'); const fromInput = $('#from'); const toInput = $('#to');
const dateInput = $('#date'); const returnInput = $('#return-date'); const timeInput = $('#time');
const searchButton = $('#search'); const results = $('#results'); const list = $('#itineraries');
const ICONS = { train: 'i-train', bus: 'i-bus', car: 'i-car', plane: 'i-plane' };

// Date locale : toISOString() donnerait la veille entre minuit et 2 h du matin.
const isoDay = day => `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
const today = isoDay(new Date());
dateInput.value = today; dateInput.min = today; returnInput.min = today;

const state = { roundTrip: false, legs: [], leg: 0, sort: 'low', passengers: 1 };
const MAX_PASSENGERS = 9;

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const press = (group, active) => group.querySelectorAll('button').forEach(button => button.setAttribute('aria-pressed', String(button === active)));
const longDate = value => new Intl.DateTimeFormat('fr-FR', { weekday: 'long', day: 'numeric', month: 'long' }).format(new Date(`${value}T12:00:00`));
const shortDate = value => new Intl.DateTimeFormat('fr-FR', { weekday: 'short', day: 'numeric', month: 'short' }).format(new Date(`${value}T12:00:00`));
const euros = value => new Intl.NumberFormat('fr-FR', { style: 'currency', currency: 'EUR', minimumFractionDigits: Number.isInteger(value) ? 0 : 2 }).format(value);
const duration = minutes => minutes >= 60 ? `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')}` : `${minutes} min`;
// « SNCF VOYAGEURS », « FlixBus-eu » : noms bruts des données ouvertes.
const shortPlace = label => label.replace(/\(.+, (\w+)\)$/, '($1)');
const companyName = text => String(text || '').replace(/-eu\b/g, '').replace(/\b[A-Z]{5,}\b/g, word => word[0] + word.slice(1).toLowerCase());
const travellers = count => `${count} voyageur${count > 1 ? 's' : ''}`;
const changesLabel = count => count === 0 ? 'direct' : `${count} changement${count > 1 ? 's' : ''}`;

/* Ligne commune aux résultats et aux relevés */
function routeRow({ mode, name, company, start, end, time, changes, price, priced, perPerson }) {
  const node = $('#route-template').content.cloneNode(true).firstElementChild;
  node.querySelector('.route-mode use').setAttribute('href', `#${ICONS[mode] || 'i-train'}`);
  node.querySelector('.mode-name').textContent = name;
  node.querySelector('.company').textContent = companyName(company);
  node.querySelector('.start').textContent = start; node.querySelector('.end').textContent = end;
  for (let i = 0; i < Math.min(changes, 5); i += 1) node.querySelector('.line').append(el('i'));
  node.querySelector('.duration').textContent = mode === 'train' || mode === 'bus' ? `${time}, ${changesLabel(changes)}` : time;
  const priceNode = node.querySelector('.price'); priceNode.textContent = price; priceNode.classList.toggle('link', !priced);
  if (perPerson) { const share = node.querySelector('.per-person'); share.textContent = `${perPerson} / pers.`; share.hidden = false; }
  return node;
}

function segmentRow(segment) {
  const item = el('li', 'segment');
  const time = el('div', 'segment-time'); time.append(el('b', '', segment.time), el('span', '', segment.end));
  const info = el('div'); info.append(el('b', '', [segment.mode, companyName(segment.company)].filter(Boolean).join(' · ')), el('p', '', `${segment.from} → ${segment.to}`));
  const note = el('div', 'segment-note'); note.append(el('b', '', segment.cost), document.createTextNode(segment.note));
  item.append(time, info, note); return item;
}

function message(title, text) {
  const node = el('div', 'message'); node.append(el('h3', '', title), el('p', '', text)); return node;
}

function sorted(routes) {
  const value = route => state.sort === 'changes' ? route.changes ?? 0 : route[state.sort] ?? Infinity;
  // Infinity - Infinity vaut NaN : on départage alors par la durée.
  return [...routes].sort((a, b) => (value(a) === value(b) ? a.minutes - b.minutes : value(a) - value(b)));
}

function render() {
  const leg = state.legs[state.leg]; if (!leg) return;
  $('#results-title').textContent = `${leg.from} → ${leg.to}`;
  const context = [`${longDate(leg.date)}, à partir de ${leg.time}${leg.passengers > 1 ? `, prix total pour ${leg.passengers} adultes` : ''}.`.replace(/^./, letter => letter.toUpperCase())];
  if (leg.lowest) context.push(`Prix le plus bas relevé sur ce trajet${leg.passengers > 1 ? ' pour une personne' : ''} : ${euros(leg.lowest.low)} (${companyName(leg.lowest.company)}, ${shortDate(leg.lowest.date)}).`);
  if (leg.routes.length) context.push(...leg.warnings);
  $('#result-context').textContent = context.join(' ');
  $('#legs').hidden = state.legs.length < 2;
  $('#sort-row').hidden = !leg.routes.length;
  $('#count').textContent = `${leg.routes.length} trajet${leg.routes.length > 1 ? 's' : ''}`;
  list.replaceChildren();
  if (leg.error) { list.append(message('La recherche n’a pas abouti', leg.error)); return; }
  if (!leg.routes.length) { list.append(message('Aucun trajet trouvé', leg.warnings.join(' ') || 'Essayez une autre heure, une autre date ou un autre moyen de transport.')); return; }
  sorted(leg.routes).forEach((route, index) => {
    const company = route.company || route.booking_name;
    const node = routeRow({ mode: route.mode, name: route.type.replace(' direct', ''), company, start: route.start, end: route.end, time: route.duration, changes: route.changes ?? 0, price: route.price, priced: route.low != null, perPerson: route.per_person });
    const top = node.querySelector('.route-top'); const detail = node.querySelector('.route-detail');
    const toggle = open => { detail.hidden = !open; top.setAttribute('aria-expanded', String(open)); };
    top.addEventListener('click', () => toggle(detail.hidden)); toggle(index === 0);
    node.querySelector('.segments').append(...route.segments.map(segmentRow));
    const buy = node.querySelector('.buy-all');
    buy.textContent = route.tickets.length > 1 ? `Acheter les ${route.tickets.length} billets` : `Acheter sur ${route.tickets[0].seller}`;
    buy.addEventListener('click', () => openCheckout(leg, route));
    list.append(node);
  });
}

const checkout = $('#checkout');
function openCheckout(leg, route) {
  const { tickets } = route;
  $('#checkout-title').textContent = `${leg.from} → ${leg.to}${/\d/.test(route.start) ? `, ${route.start}` : ''}`;
  $('#checkout-hint').textContent = tickets.length > 1
    ? `Ce trajet demande ${tickets.length} billets, chacun sur le site de son vendeur.`
    : `Le site de ${tickets[0].seller} s’ouvre dans un nouvel onglet.`;
  if (leg.passengers > 1) $('#checkout-hint').textContent += ` Vérifiez que ${leg.passengers} voyageurs y sont bien sélectionnés.`;
  $('#checkout-list').replaceChildren(...tickets.map(ticket => {
    const item = el('li'); const text = el('div'); text.append(el('b', '', ticket.seller), ...ticket.labels.map(label => el('small', '', label)));
    item.append(text, el('b', '', ticket.price));
    if (tickets.length > 1) item.append(Object.assign(el('a', 'checkout-pay', `Payer sur ${ticket.seller}`), { href: ticket.url, target: '_blank', rel: 'noopener noreferrer' }));
    return item;
  }));
  $('#checkout-total').textContent = route.price;
  $('#checkout-blocked').hidden = true;
  $('#checkout-open-all').textContent = tickets.length > 1 ? 'Ouvrir tous les sites' : `Continuer sur ${tickets[0].seller}`;
  $('#checkout-open-all').onclick = () => {
    // Un onglet par vendeur ; certains navigateurs n'autorisent qu'un onglet par clic.
    const opened = tickets.map(ticket => { const tab = window.open(ticket.url, '_blank'); if (tab) tab.opener = null; return tab; });
    if (opened.some(tab => tab === null)) $('#checkout-blocked').hidden = false;
  };
  checkout.showModal();
}
checkout.addEventListener('click', event => { if (event.target === checkout) checkout.close(); });

async function requestLeg(from, to, date, time, transportModes, passengers) {
  const leg = { passengers, from, to, date, time, routes: [], warnings: [], lowest: null, error: '' };
  try {
    const response = await fetch('/api/itineraries', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ from, to, date, time, transportModes, passengers }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    Object.assign(leg, { from: data.from, to: data.to, routes: data.routes, warnings: data.warnings || [], lowest: data.lowest });
  } catch (error) {
    leg.error = error instanceof TypeError || !error.message ? 'Le serveur ne répond pas. Réessayez dans un instant.' : error.message;
  }
  return leg;
}

function formProblem(modes) {
  if (!fromInput.value.trim()) return [fromInput, 'Indiquez une ville de départ.'];
  if (!toInput.value.trim()) return [toInput, 'Indiquez une ville d’arrivée.'];
  if (!dateInput.value) return [dateInput, 'Choisissez une date.'];
  if (state.roundTrip && (!returnInput.value || returnInput.value < dateInput.value)) return [returnInput, 'Choisissez une date de retour après l’aller.'];
  if (!modes.length) return [$('input[name=transport]'), 'Gardez au moins un moyen de transport.'];
  return null;
}

async function searchTrip() {
  if (searchButton.disabled) return;
  const modes = [...document.querySelectorAll('input[name=transport]:checked')].map(input => input.value);
  const problem = formProblem(modes); const error = $('#form-error');
  error.hidden = !problem;
  if (problem) { error.textContent = problem[1]; problem[0].focus(); return; }
  const from = fromInput.value.trim(); const to = toInput.value.trim(); const time = timeInput.value || '08:00';
  searchButton.disabled = true; searchButton.textContent = 'Recherche…';
  results.hidden = false; $('#legs').hidden = true; $('#sort-row').hidden = true;
  $('#results-title').textContent = `${from} → ${to}`; $('#result-context').textContent = 'Lecture des horaires et des prix chez les transporteurs.';
  list.replaceChildren(...[1, 2, 3].map(() => { const row = el('div', 'skeleton'); row.append(el('i'), el('i'), el('i')); return row; }));
  results.scrollIntoView({ block: 'start' });
  const requests = [requestLeg(from, to, dateInput.value, time, modes, state.passengers)];
  if (state.roundTrip) requests.push(requestLeg(to, from, returnInput.value, '08:00', modes, state.passengers));
  state.legs = await Promise.all(requests); state.leg = 0; press($('#legs'), $('#legs button'));
  searchButton.disabled = false; searchButton.textContent = 'Comparer';
  if (!state.legs[0].error) { fromInput.value = state.legs[0].from; toInput.value = state.legs[0].to; }
  render();
}

/* Prix relevés par la collecte du serveur */
async function loadBoard() {
  try {
    const { departures, updated } = await (await fetch('/api/departures')).json();
    if (!departures.length) return;
    $('#board-context').textContent = `Relevés par EasyTrip le ${new Intl.DateTimeFormat('fr-FR', { dateStyle: 'long', timeStyle: 'short' }).format(new Date(updated))}. Pour la SNCF, c’est le bas de la fourchette officielle. Prix pour une personne.`;
    $('#departures').replaceChildren(...departures.map(row => {
      const node = routeRow({ mode: row.mode, name: `${shortPlace(row.origin)} → ${shortPlace(row.destination)}`, company: `${shortDate(row.travel_date)}, ${row.company}`, start: row.depart, end: row.arrive, time: duration(row.duration), changes: row.transfers, price: row.exact ? euros(row.low) : `dès ${euros(Math.round(row.low))}`, priced: true });
      node.classList.add('board-row'); node.querySelector('.route-detail').remove();
      const top = node.querySelector('.route-top'); top.removeAttribute('aria-expanded');
      top.addEventListener('click', () => { fromInput.value = row.origin; toInput.value = row.destination; dateInput.value = row.travel_date; timeInput.value = '08:00'; searchTrip(); });
      return node;
    }));
    $('#board').hidden = false;
  } catch { /* la section reste masquée : la recherche n'en dépend pas */ }
}

/* Villes proposées pendant la saisie, avec leur département */
function setupSuggestions(input) {
  const box = $(`#${input.id}-list`); let timer; let latest = 0; let active = -1;
  const close = () => { clearTimeout(timer); latest += 1; active = -1; box.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); };
  const choose = option => { input.value = option.textContent; close(); };
  const highlight = index => {
    const options = [...box.children]; active = (index + options.length) % options.length;
    options.forEach((option, i) => option.setAttribute('aria-selected', String(i === active)));
    input.setAttribute('aria-activedescendant', options[active].id);
  };
  input.addEventListener('input', () => {
    close(); const text = input.value.trim(); if (text.length < 2) return;
    const request = latest;
    timer = setTimeout(async () => {
      try {
        const { places = [] } = await (await fetch(`/api/places?${new URLSearchParams({ q: text })}`)).json();
        if (request !== latest || !places.length) return; // réponse dépassée par une frappe plus récente
        box.replaceChildren(...places.map((label, i) => { const option = el('li', '', label); option.id = `${input.id}-option-${i}`; option.setAttribute('role', 'option'); option.setAttribute('aria-selected', 'false'); return option; }));
        box.hidden = false; input.setAttribute('aria-expanded', 'true');
      } catch { /* la recherche marche aussi sans proposition */ }
    }, 250);
  });
  input.addEventListener('keydown', event => {
    if (box.hidden) return;
    if (event.key === 'ArrowDown') { event.preventDefault(); highlight(active + 1); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); highlight(active < 0 ? -1 : active - 1); }
    else if (event.key === 'Enter' && active >= 0) { event.preventDefault(); choose(box.children[active]); }
    else if (event.key === 'Escape') close();
  });
  box.addEventListener('mousedown', event => event.preventDefault()); // garde le focus dans le champ
  box.addEventListener('click', event => { const option = event.target.closest('li'); if (option) choose(option); });
  input.addEventListener('blur', close); form.addEventListener('submit', close);
}
[fromInput, toInput].forEach(setupSuggestions);

form.addEventListener('submit', event => { event.preventDefault(); searchTrip(); });
$('.swap').addEventListener('click', () => { [fromInput.value, toInput.value] = [toInput.value, fromInput.value]; });
$('.trip-type').addEventListener('click', event => {
  const button = event.target.closest('button'); if (!button) return;
  press(event.currentTarget, button); state.roundTrip = button.dataset.trip === 'retour'; $('#return-field').hidden = !state.roundTrip;
  if (state.roundTrip && returnInput.value < dateInput.value) returnInput.value = dateInput.value;
});
function changePassengers(step) {
  state.passengers = Math.min(MAX_PASSENGERS, Math.max(1, state.passengers + step));
  $('#passengers').textContent = travellers(state.passengers);
  $('#fewer').disabled = state.passengers === 1; $('#more').disabled = state.passengers === MAX_PASSENGERS;
}
$('#fewer').addEventListener('click', () => changePassengers(-1));
$('#more').addEventListener('click', () => changePassengers(1));
dateInput.addEventListener('change', () => { returnInput.min = dateInput.value; if (returnInput.value && returnInput.value < dateInput.value) returnInput.value = dateInput.value; });
$('#sort').addEventListener('click', event => { const button = event.target.closest('button'); if (!button) return; press(event.currentTarget, button); state.sort = button.dataset.sort; render(); });
$('#legs').addEventListener('click', event => { const button = event.target.closest('button'); if (!button) return; press(event.currentTarget, button); state.leg = Number(button.dataset.leg); render(); });
loadBoard();
