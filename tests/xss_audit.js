// (tests/test_xss_audit.py startet dieses Skript.) Lädt eine XSS-Variante des Dashboards und prüft: kein Skript läuft, keine Konsolenfehler, keine eingeschleusten Elemente.
let pw; try { pw = require('playwright'); } catch { pw = require(process.env.OLE_PLAYWRIGHT || '/opt/node-tools/node_modules/playwright'); }
const {chromium} = pw;
const port = process.argv[2], label = process.argv[3];
(async()=>{
  const b = await chromium.launch(); let fail = 0;
  for (const [w,h] of (process.env.OLE_XSS_WIDTHS || '360,1280').split(',').map(x => [+x, 800])) {
    const ctx = await b.newContext({viewport:{width:w,height:h}});
    const pg = await ctx.newPage(); const errs = [];
    pg.on('console', m => { if (m.type()==='error') errs.push(m.text()); });
    pg.on('pageerror', e => errs.push('pageerror: ' + e));
    pg.on('dialog', d => { errs.push('dialog: ' + d.message()); d.dismiss(); });
    pg.on('popup', () => errs.push('popup geöffnet'));
    await pg.goto(`http://localhost:${port}/`); await pg.waitForSelector('#list tbody tr', {timeout: 5000});
    const check = async (step) => {
      const bad = await pg.evaluate(() => ({
        xss: window.__xss, imgs: document.querySelectorAll('img').length,
        inl: [...document.querySelectorAll('[onerror],[onload],[onmouseover],[onclick]')].length,
        scripts: document.querySelectorAll('script:not([src])').length,
        svgs: [...document.querySelectorAll('svg')].filter(s => s.hasAttribute('onload')).length,
        jsLinks: [...document.querySelectorAll('a[href]')].filter(a => /^javascript:/i.test(a.getAttribute('href'))).length}));
      if (bad.xss !== undefined || bad.imgs || bad.inl || bad.scripts !== 1 || bad.svgs || bad.jsLinks) { fail++; console.log(`FAIL ${label} ${w}px ${step}`, JSON.stringify(bad)); }
    };
    await check('liste');
    await pg.click('#trefferbox summary'); await check('trefferquote');
    for (const id of ['#heute', '#treffer']) if (label === 'keep' && !await pg.locator(`${id} button, ${id} table`).count()) { fail++; console.log('FAIL leer: ' + id); }
    await pg.click('#secbox summary'); await pg.click('#matrixbox summary'); await check('sektoren+matrix');
    const secs = await pg.locator('.sec:not([disabled])'); if (await secs.count()) { await secs.first().click(); await check('sektor-filter'); await pg.click('.sec.on'); }
    await pg.locator('#matrix [data-key]').first().click(); await pg.waitForTimeout(150); await check('matrix-klick');
    await pg.keyboard.press('Escape');
    await pg.fill('#q', 'window'); await pg.waitForTimeout(250); await check('suche'); await pg.fill('#q', '');
    await pg.click('[data-tab=ipo]'); await check('ipo');
    await pg.click('[data-tab=ohne]'); await check('ohne-phase');
    for (const p of ['frueh','sicher','steigt']) { await pg.click(`[data-tab=firmen]`); await pg.click(`[data-preset=${p}]`); await check('preset ' + p); await pg.click(`[data-preset=${p}]`); }
    await pg.click('[data-tab=politik]'); await check('politik');
    if (await pg.locator('#list tbody tr').count()) { await pg.locator('#list tbody tr').first().click(); await pg.waitForTimeout(150); await check('politik-detail'); await pg.keyboard.press('Escape'); }
    await pg.click('[data-tab=firmen]');
    // alle Firmen-Details öffnen (auch die mit Analyse)
    const n = await pg.locator('#list tbody tr').count(); let opened = 0, analysen = 0;
    for (let i = 0; i < Math.min(n, 60); i++) {
      await pg.locator('#list tbody tr .namebtn').nth(i).click(); await pg.waitForTimeout(40);
      if (i === 0) {  // Kerzen-Chart: Zeiträume wechseln und Werte anzeigen
        await pg.waitForTimeout(250);
        for (const b of await pg.locator('#kursbox [data-krange]').all()) { await b.click(); }
        const kc = pg.locator('#kurschart .chart');
        if (await kc.count()) { const bb = await kc.boundingBox(); await pg.mouse.move(bb.x + bb.width * 0.7, bb.y + 40); await check('kerzen-hover'); }
      }
      if (await pg.locator('#anbox').count()) { await pg.waitForSelector('#anbox', {state: 'detached', timeout: 5000}); analysen++; }
      if (i % 4 === 0) await check('detail ' + i);
      if (await pg.locator('#detail [data-peer]').count()) { await pg.locator('#detail [data-peer]').first().click(); }
      if (await pg.locator('#detail #cmpbtn').count()) { await pg.locator('#detail #cmpbtn').click(); }
      await pg.keyboard.press('Escape'); opened++;
    }
    await check('nach allen Details');
    analysen += await pg.evaluate(() => ANALYSEN.size);
    if (!analysen) { fail++; console.log('FAIL keine Analyse geladen'); }
    // Vergleich zweier Firmen
    if (await pg.locator('#cmpclear').count()) await pg.click('#cmpclear');  // Zustand aus der Detail-Schleife verwerfen
    await pg.locator('#list tbody tr .namebtn').nth(0).click(); await pg.click('#cmpbtn'); await pg.keyboard.press('Escape');
    await pg.locator('#list tbody tr .namebtn').nth(1).click(); await pg.click('#cmpbtn'); await pg.keyboard.press('Escape');
    await pg.waitForTimeout(150); await check('tray'); await pg.click('#cmpopen'); await check('vergleich');
    await pg.selectOption('select[data-slot="1"]', {index: 3}); await check('vergleich-tausch'); await pg.keyboard.press('Escape');
    // Watchlist-Import mit Nutzlast-Schlüsseln
    await pg.click('[data-tab=watch]'); await pg.click('#watchtools summary');
    await pg.fill('#wcode', JSON.stringify({ole: 1, watchlist: ['<img src=x onerror=window.__xss=1>', '"><script>window.__xss=1</script>']}));
    await pg.click('#wimport'); await check('watch-import'); await pg.click('#wcopy'); await check('watch-export');
    // Politik-Signal-Zeilen mit Details-Link, Watchlist-Tab
    await pg.click('[data-tab=watch]'); await check('watch');
    // Termin-Kalender: Filter, Watchlist, Export, Firma öffnen
    await pg.click('[data-tab=termine]'); await check('termine');
    for (const b of await pg.locator('[data-agart]').all()) { await b.click(); await check('termine-filter'); }
    await pg.locator('[data-agart=""]').click();
    await pg.click('#agwatch'); await check('termine-watch'); await pg.click('#agwatch');
    if (await pg.locator('#agics:not([disabled])').count()) { await pg.click('#agics'); await check('termine-ics'); }
    for (const r of ['heute', 'woche', 'alle', 'vergangen', 'monat']) { await pg.click(`[data-agrange=${r}]`); await check('termine-zeitraum ' + r); }
    await pg.click('#agbezug'); await check('termine-ohne-bezug'); await pg.click('#agbezug');
    for (const id of ['#agfirma', '#agland', '#aggremium']) { if (await pg.locator(`${id} option`).count() > 1) { await pg.selectOption(id, {index: 1}); await check('termine-auswahl ' + id); await pg.selectOption(id, {index: 0}); } }
    await pg.click('[data-agrange=alle]');
    const evs = pg.locator('#list [data-ev]');
    for (let i = 0; i < Math.min(await evs.count(), 4); i++) { await evs.nth(i).click(); await pg.waitForTimeout(60); await check('ereignis-detail ' + i);
      if (await pg.locator('#detail [data-agopen]').count()) { await pg.locator('#detail [data-agopen]').first().click(); await pg.waitForTimeout(60); await check('ereignis-firma ' + i); }
      await pg.keyboard.press('Escape'); }
    const ag = pg.locator('#list [data-agopen]');
    for (let i = 0; i < Math.min(await ag.count(), 6); i++) { await ag.nth(i).click(); await pg.waitForTimeout(60); await check('termin-detail ' + i); await pg.keyboard.press('Escape'); }
    if (errs.length) { fail++; console.log(`FAIL ${label} ${w}px Konsole:`, errs.slice(0, 5)); }
    console.log(`${label} ${w}px: ${n} Zeilen, ${opened} Details geöffnet, window.__xss=${await pg.evaluate('window.__xss')}`);
    await ctx.close();
  }
  await b.close(); console.log(fail ? `AUDIT FEHLGESCHLAGEN (${fail})` : `AUDIT OK ${label}`); process.exit(fail ? 1 : 0);
})();
