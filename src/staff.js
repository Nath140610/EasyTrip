const $ = selector => document.querySelector(selector);
let password = ''; // gardé en mémoire seulement : redemandé à chaque ouverture
let shown = 0;

const day = value => new Intl.DateTimeFormat('fr-FR', { dateStyle: 'medium' }).format(new Date(`${value}T12:00:00`));
const moment = value => new Intl.DateTimeFormat('fr-FR', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value));
const euros = value => new Intl.NumberFormat('fr-FR', { style: 'currency', currency: 'EUR' }).format(value);

function price(row) {
  if (row.low === null) return 'Non publié';
  return row.low === row.high ? euros(row.low) : `${euros(row.low)} à ${euros(row.high)}`;
}

function showRows(rows, append) {
  const body = $('#rows');
  if (!append) { body.replaceChildren(); shown = 0; }
  rows.forEach(row => {
    const line = document.createElement('tr');
    [`${row.origin} → ${row.destination}`, day(row.travel_date), row.mode === 'train' ? 'Train' : 'Bus', row.company, `${row.depart} à ${row.arrive}`, price(row), moment(row.seen_at)]
      .forEach((text, index) => { const cell = document.createElement('td'); cell.textContent = text; if (index === 5) cell.className = 'num'; line.append(cell); });
    body.append(line);
  });
  shown += rows.length;
}

function showState(state) {
  $('#switch').setAttribute('aria-checked', String(state.active));
  $('#switch').disabled = state.locked;
  const last = state.last && !state.last.startsWith('2000') ? ` Dernier passage le ${moment(state.last)}.` : '';
  const text = state.locked ? 'Bloquée par le réglage COLLECTE=0 du serveur.'
    : !state.active ? `Désactivée. Le serveur ne cherche que quand un visiteur le demande.${last}`
      : state.running ? 'Active. Un passage est en cours.'
        : `Active, toutes les ${state.hours} heures quand le serveur est réveillé.${last}`;
  $('#switch-status').textContent = text + (state.permanent ? '' : ' Base temporaire : données et réglage seront perdus au redémarrage de Render.');
  $('#total').textContent = `${state.total} ligne${state.total > 1 ? 's' : ''} sur ${state.limit} au maximum, les plus récentes d’abord.`;
  $('#more').hidden = shown >= state.total;
}

async function call(options = {}, append = false) {
  const buttons = document.querySelectorAll('button'); buttons.forEach(button => { button.disabled = true; });
  const error = $('#error'); error.hidden = true;
  let state = null;
  try {
    const response = await fetch('/api/staff', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password, ...options }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    state = data;
  } catch (problem) {
    error.textContent = problem instanceof TypeError || !problem.message ? 'Le serveur ne répond pas. Réessayez dans un instant.' : problem.message;
    error.hidden = false;
  }
  buttons.forEach(button => { button.disabled = false; });
  if (!state) return;
  $('#login').hidden = true; $('#panel').hidden = false;
  showRows(state.rows, append); showState(state);
}

$('#login').addEventListener('submit', event => { event.preventDefault(); password = $('#password').value; $('#password').value = ''; call(); });
$('#switch').addEventListener('click', () => call({ active: $('#switch').getAttribute('aria-checked') !== 'true' }));
$('#refresh').addEventListener('click', () => call());
$('#more').addEventListener('click', () => call({ offset: shown }, true));
