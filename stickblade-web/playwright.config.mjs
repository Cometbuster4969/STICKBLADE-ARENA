import {defineConfig} from '@playwright/test';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {readFileSync} from 'node:fs';
// Refuse to exercise a public deployment with regression test traffic.
const manifest=JSON.parse(readFileSync(new URL('./.next/routes-manifest.json',import.meta.url),'utf8'));
const routes=Array.isArray(manifest.rewrites)?manifest.rewrites:Object.values(manifest.rewrites).flat();
if(!routes.some(r=>r.source==='/api/:path*' && r.destination==='http://127.0.0.1:8000/api/:path*')){
  throw new Error('Build the local-only E2E bundle with BACKEND_ORIGIN=http://127.0.0.1:8000 npm run build first.');
}
export default defineConfig({
  testDir:'./tests/e2e', fullyParallel:false, workers:1,
  timeout:45000, retries:0, reporter:'list',
  use:{baseURL:'http://127.0.0.1:3000', headless:true, trace:'retain-on-failure',
    launchOptions:process.env.CHROMIUM_EXECUTABLE ? {
      executablePath:process.env.CHROMIUM_EXECUTABLE,
      args:['--no-sandbox','--disable-dev-shm-usage','--no-zygote'],
    } : {}},
  webServer:[
    {command:`${process.env.PYTHON || 'python3'} -m uvicorn server:app --app-dir ../stickblade --host 0.0.0.0 --port 8000 --no-proxy-headers`,
     url:'http://127.0.0.1:8000/api/health',reuseExistingServer:false,
     env:{SDL_VIDEODRIVER:'dummy',SDL_AUDIODRIVER:'dummy',
       STICKBLADE_DATA_DIR:path.join(tmpdir(),`stickblade-e2e-${process.pid}`),
       OPENROUTER_API_KEY:'',GROQ_API_KEY:'',OPENAI_API_KEY:'',GEMINI_API_KEY:'',
       RL_REQS_PER_MIN:'10000',MAX_MATCHES_PER_DAY:'1000'}},
    {command:'npm start -- --hostname 0.0.0.0 --port 3000',
     url:'http://127.0.0.1:3000',reuseExistingServer:false},
  ],
});
