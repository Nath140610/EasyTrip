import { defineConfig, loadEnv } from 'vite';

export default defineConfig(({ mode }) => {
  const { NATHGPT_API_KEY, SNCF_API_KEY, NAVITIA_API_KEY } = loadEnv(mode, process.cwd(), '');
  const json = (res, status, payload) => {
    res.statusCode = status;
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(payload));
  };
  const readBody = async req => {
    let body = '';
    for await (const chunk of req) body += chunk;
    return JSON.parse(body || '{}');
  };
  const apiHeaders = key => ({ Authorization: `Basic ${Buffer.from(`${key}:`).toString('base64')}` });
  const apiGet = async (url, key) => {
    const response = await fetch(url, { headers: apiHeaders(key) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error?.message || data.message || `API indisponible (${response.status}).`);
    return data;
  };
  const resolvePlace = async (query) => {
    if (SNCF_API_KEY) {
      const data = await apiGet(`https://api.sncf.com/v1/coverage/sncf/places?q=${encodeURIComponent(query)}`, SNCF_API_KEY);
      const place = data.places?.find(item => item.stop_area || item.address || item.administrative_region) || data.places?.[0];
      if (place) return place.id;
    }
    if (NAVITIA_API_KEY) {
      const data = await apiGet(`https://api.navitia.io/v1/coverage/fr/places?q=${encodeURIComponent(query)}`, NAVITIA_API_KEY);
      const place = data.places?.find(item => item.stop_area || item.address || item.administrative_region) || data.places?.[0];
      if (place) return place.id;
    }
    throw new Error(`Ville introuvable : ${query}`);
  };
  const formatDateTime = value => {
    const [date, time] = String(value || '').split('T');
    return date && time ? `${date.replaceAll('-', '')}T${time.replace(':', '')}` : '';
  };
  const displayTime = value => {
    const text = String(value || '');
    return text.length >= 13 ? `${text.slice(9, 11)}:${text.slice(11, 13)}` : '--:--';
  };
  const duration = seconds => {
    const minutes = Math.max(1, Math.round(Number(seconds || 0) / 60));
    return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')}`;
  };
  const trainRoutes = async ({ from, to, date, time }) => {
    if (!SNCF_API_KEY && !NAVITIA_API_KEY) throw new Error('Ajoutez SNCF_API_KEY ou NAVITIA_API_KEY dans le fichier .env.');
    const [fromId, toId] = await Promise.all([resolvePlace(from), resolvePlace(to)]);
    const params = new URLSearchParams({ from: fromId, to: toId, datetime: formatDateTime(`${date}T${time || '08:00'}`), datetime_represents: 'departure', count: '5' });
    const apiKey = SNCF_API_KEY || NAVITIA_API_KEY;
    const endpoint = SNCF_API_KEY ? 'https://api.sncf.com/v1/coverage/sncf/journeys' : 'https://api.navitia.io/v1/coverage/fr/journeys';
    const data = await apiGet(`${endpoint}?${params}`, apiKey);
    return (data.journeys || []).slice(0, 5).map(journey => {
      const sections = (journey.sections || []).filter(section => section.type === 'public_transport' || section.type === 'street_network');
      const trainSections = sections.filter(section => /train|tgv|ter|inoui|ouigo|intercités/i.test(`${section.display_informations?.commercial_mode_name || ''} ${section.display_informations?.physical_mode || ''} ${section.display_informations?.label || ''}`));
      const useful = trainSections.length ? trainSections : sections;
      const first = useful[0] || sections[0] || {};
      const last = useful[useful.length - 1] || first;
      const start = journey.departure_date_time || first.departure_date_time;
      const end = journey.arrival_date_time || last.arrival_date_time;
      const segments = useful.map(section => ({
        time: displayTime(section.departure_date_time), end: displayTime(section.arrival_date_time), mode: section.display_informations?.commercial_mode_name || section.display_informations?.physical_mode || 'Train', company: section.display_informations?.network || section.display_informations?.label || 'SNCF Voyageurs', from: section.from?.name || from, to: section.to?.name || to, cost: 'Tarif à vérifier', note: 'Horaires issus de l’API SNCF. Le prix et la disponibilité sont à confirmer sur le site du transporteur.'
      }));
      return { type: 'SNCF', tone: 'orange', start: displayTime(start), end: displayTime(end), duration: duration(journey.duration), price: 'À vérifier', segments: segments.length ? segments : [{ time: displayTime(start), end: displayTime(end), mode: 'Train', company: 'SNCF Voyageurs', from, to, cost: 'Tarif à vérifier', note: 'Horaires issus de l’API SNCF.' }] };
    });
  };
  return {
    plugins: [{
      name: 'nathgpt-itineraries',
      configureServer(server) {
        server.middlewares.use('/api/train-itineraries', async (req, res) => {
          if (req.method !== 'POST') { json(res, 405, { error: 'Méthode non autorisée.' }); return; }
          try { json(res, 200, { routes: await trainRoutes(await readBody(req)) }); }
          catch (error) { json(res, 502, { error: error.message || 'La recherche SNCF est indisponible.' }); }
        });
        server.middlewares.use('/api/itineraries', async (req, res) => {
          if (req.method !== 'POST') { res.statusCode = 405; res.end(); return; }
          if (!NATHGPT_API_KEY) {
            res.statusCode = 500; res.setHeader('Content-Type', 'application/json');
            res.end(JSON.stringify({ error: 'NATHGPT_API_KEY est absente du fichier .env.' })); return;
          }
          try {
            const { from, to, date, time, transportModes = [] } = await readBody(req);
            const selectedModes = transportModes.length ? transportModes.join(', ') : 'aucun mode sélectionné';
            const prompt = `Propose jusqu'à 3 itinéraires plausibles entre ${from} et ${to}, le ${date} vers ${time}. Utilise uniquement ces moyens de transport : ${selectedModes}. Si aucun moyen n'est sélectionné, indique qu'aucune recherche ne peut être faite. Les données ne sont pas en temps réel : ne prétends jamais qu'un horaire, prix ou transporteur est confirmé. Réponds uniquement avec un JSON valide de la forme {"routes":[{"type":"...","start":"HH:MM","end":"HH:MM","duration":"...","price":"...","segments":[{"time":"HH:MM","end":"HH:MM","mode":"...","company":"...","from":"...","to":"...","cost":"..."}]}]}.`;
            const apiResponse = await fetch('https://nathgpt.onrender.com/v1/chat/completions', {
              method: 'POST', headers: { Authorization: `Bearer ${NATHGPT_API_KEY}`, 'Content-Type': 'application/json' },
              body: JSON.stringify({ model: 'nathgpt', messages: [{ role: 'user', content: prompt }] })
            });
            const data = await apiResponse.json();
            if (!apiResponse.ok) throw new Error(data.error?.message || 'NathGPT a refusé la requête.');
            res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify({ content: data.choices?.[0]?.message?.content || '' }));
          } catch (error) {
            res.statusCode = 502; res.setHeader('Content-Type', 'application/json');
            res.end(JSON.stringify({ error: error.message || 'Erreur de recherche IA.' }));
          }
        });
      }
    }],
    build: {
      minify: false,
      cssMinify: false,
      rollupOptions: { output: { entryFileNames: 'assets/[name].js', assetFileNames: 'assets/[name][extname]' } }
    }
  };
});
