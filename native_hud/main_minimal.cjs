'use strict';
const fs = require('fs');
const os = require('os');

const DEBUG_LOG = 'C:\\jarvis-hud-debug.log';
function dlog(...args) {
  try {
    const msg = new Date().toISOString() + ' ' + args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' ');
    fs.appendFileSync(DEBUG_LOG, msg + '\n');
  } catch (e) {
    console.error('[HUD] dlog failed:', e);
  }
}

dlog('[HUD] MINIMAL main.cjs loaded', { argv: process.argv, env: { JARVIS_HUD_URL: process.env.JARVIS_HUD_URL, JARVIS_HUD_OWNER_PID: process.env.JARVIS_HUD_OWNER_PID }, versions: { electron: process.versions.electron, node: process.versions.node } });

// Just exit cleanly
setTimeout(() => {
  dlog('[HUD] Exiting cleanly');
  process.exit(0);
}, 100);