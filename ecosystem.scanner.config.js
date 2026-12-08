const path = require('path');

const python = process.env.FUTURES_PORTFOLIO_PYTHON || path.join(
  __dirname, '.venv', ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python'])
);

module.exports = {
  apps: [{
    name: 'daily-universe-scheduler',
    cwd: __dirname,
    script: './scanner/daily_universe_scheduler.py',
    interpreter: python,
    instances: 1,
    exec_mode: 'fork',
    restart_delay: 10000,
    env: { PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' }
  }]
};
