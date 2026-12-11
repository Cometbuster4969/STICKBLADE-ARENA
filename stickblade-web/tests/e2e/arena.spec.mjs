import {test,expect} from '@playwright/test';

test('production home is hydrated and accessible at mobile width',async({page})=>{
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.setViewportSize({width:390,height:844});
  await page.goto('/');
  await expect(page.getByRole('combobox',{name:'Model 1',exact:true})).toBeVisible();
  await page.getByRole('combobox',{name:'Model 1',exact:true}).selectOption('mock:duelist');
  await page.getByRole('combobox',{name:'Model 2',exact:true}).selectOption('bot:pro');
  await expect(page.getByRole('button',{name:'⚔ Fight',exact:true})).toBeEnabled();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.getByRole('button',{name:'⚔ Fight',exact:true}).click();
  await expect(page.getByRole('group',{name:'Tactical vote'})).toBeVisible({timeout:25000});
  expect(errors).toEqual([]);
});

test('blind replay renders, casts full vote, reveals globally and reloads',async({page,request})=>{
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const creation=await request.post('/api/match',{data:{model_a:'mock:duelist',model_b:'bot:pro',
    sharp:['tip'],seed:2024,match_length:'sprint'}});
  expect(creation.ok()).toBeTruthy();const {match_id:id}=await creation.json();
  await expect.poll(async()=> (await (await request.get(`/api/match/${id}`)).json()).status).toBe('done');
  const blind=await (await request.get(`/api/replay/${id}`)).json();
  expect(JSON.stringify(blind)).not.toContain('mock:duelist');
  expect(blind.meta.provenance.model_used_a).toBeUndefined();
  await page.goto(`/replay?id=${id}`);
  await expect(page.locator('canvas').first()).toBeVisible();
  await expect(page.getByRole('group',{name:'Tactical vote'})).toBeVisible();
  await page.getByRole('group',{name:'Tactical vote'}).getByRole('button',{name:/Fighter A/}).click();
  // One component owns all vote metadata; the page must not discard it.
  await page.getByRole('button',{name:/Add detail/}).click();
  await page.getByRole('group',{name:'More entertaining'}).getByRole('button',{name:'Fighter B',exact:true}).click();
  await page.getByLabel(/How confident are you/).selectOption('4');
  await page.getByLabel(/I am an experienced evaluator/).check();
  const submitted=page.waitForRequest(r=>r.url().endsWith(`/api/vote/${id}`) && r.method()==='POST');
  await page.getByRole('button',{name:'Submit vote & reveal models'}).click();
  const payload=(await submitted).postDataJSON();
  expect(payload).toMatchObject({choice:'a',entertainment:'b',confidence:4,voter_tier:'expert'});
  await expect(page.getByText('Reveal — who they were',{exact:false})).toBeVisible();
  const revealed=await (await request.get(`/api/replay/${id}`)).json();
  expect(JSON.stringify(revealed)).toContain('mock:duelist');
  await page.reload();
  await expect(page.getByText('Reveal — who they were',{exact:false})).toBeVisible();
  await expect(page.getByRole('group',{name:'Tactical vote'})).toHaveCount(0);
  await expect(page.getByRole('button',{name:/embed/i})).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('leaderboard filters and security headers survive production build',async({page,request})=>{
  const response=await page.goto('/leaderboard');
  expect(response.headers()['x-frame-options']).toBe('DENY');
  expect(response.headers()['content-security-policy']).toContain("frame-ancestors 'none'");
  expect(response.headers()['content-security-policy']).not.toContain("'unsafe-eval'");
  await expect(page.getByRole('heading',{name:/leaderboard/i}).first()).toBeVisible();
  await page.getByRole('group',{name:'Weapon',exact:true}).getByRole('button',{name:'🏹 Bow',exact:true}).click();
  await expect(page.getByRole('button',{name:'🏹 Bow',exact:true})).toHaveAttribute('aria-pressed','true');
  expect((await request.get('/api/debug/openrouter_ping')).status()).toBe(403);
});


test('untrusted replay result text cannot inject HTML',async({page,request})=>{
  const rows=await (await request.get('/api/recent')).json();
  const id=rows[0].match_id;
  const replay=await (await request.get(`/api/replay/${id}`)).json();
  const attack='<img src=x onerror="window.__replayXss=true">';
  replay.meta.winner=attack;replay.meta.result={...(replay.meta.result||{}),method:attack};
  await page.route(`**/api/replay/${id}`,route=>route.fulfill({json:replay}));
  await page.goto(`/replay?id=${id}`);
  await expect(page.locator('#cardResult')).toContainText(attack);
  await expect(page.locator('#cardResult img')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__replayXss)).toBeUndefined();
});


test('server HTML uses a neutral loading state, never a false empty leaderboard',async({request})=>{
  for(const path of ['/','/leaderboard']){
    const html=await (await request.get(path)).text();
    expect(html).toContain('Loading ratings for this cell');
    expect(html).not.toContain('No human-voted ratings yet for this cell');
  }
});

test('default Elo cell is explicit and contacts are not presented as accuracy',async({page})=>{
  const row={model:'fixture/a',name:'Fixture model',rating:1016,n:1,wins:1,losses:0,draws:0,
    weapon:'sword',sharp:'tip',mode:'macro',arena:'normal',blindfolded:false,
    win_rate:1,win_rate_lo:.2065,win_rate_hi:1,prompt_version:2};
  let requested;
  await page.route(/\/api\/leaderboard\?/,route=>{
    requested=new URL(route.request().url());
    return route.fulfill({json:[row]});
  });
  await page.route(/\/api\/leaderboard\/objective\?/,route=>route.fulfill({json:[{
    model:'fixture/a',matches:1,hits_landed:51,hits_attempted:24,
    contacts_per_decision:2.125,hit_rate:2.125,fallback_matches:1,fallback_match_rate:1,
  }]}));
  await page.goto('/leaderboard');
  await page.getByRole('button',{name:'Why is Fixture model ranked 1?'}).click();
  await expect(page.getByText('2.13× contacts/decision',{exact:false})).toBeVisible();
  await expect(page.getByText('213%',{exact:false})).toHaveCount(0);
  expect(Object.fromEntries(requested.searchParams)).toEqual({sharp:'tip',weapon:'sword',mode:'macro',arena:'normal',blindfolded:'false'});
  await expect(page.getByText('1 of 1 matches used the scripted fallback',{exact:false})).toBeVisible();
});
