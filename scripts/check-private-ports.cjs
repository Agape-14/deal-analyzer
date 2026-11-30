const { parseArgs } = require('node:util');

function port(values, name) {
  const value = values[name];
  if (typeof value !== 'string' || !/^[0-9]{1,5}$/.test(value) || Number(value) < 1 || Number(value) > 65535) {
    throw new Error(`--${name} must be a port from 1 to 65535`);
  }
  return Number(value);
}

function checkPrivatePorts(values) {
  const api = port(values, 'api-port');
  const apiTarget = port(values, 'api-target-port');
  const web = port(values, 'web-port');
  const tunnel = port(values, 'tunnel-origin-port');
  const webStart = values['web-start-port'] === undefined ? web : port(values, 'web-start-port');
  const errors = [];
  if (api !== apiTarget) errors.push(`Next.js targets API port ${apiTarget}, but the API listens on ${api}`);
  if (web !== tunnel) errors.push(`Cloudflare targets web port ${tunnel}, but the web service declares ${web}`);
  if (webStart !== web) errors.push(`The web start command uses port ${webStart}, but the web service declares ${web}`);
  return errors;
}

if (require.main === module) {
  try {
    const options = Object.fromEntries(['api-port', 'api-target-port', 'web-port', 'tunnel-origin-port', 'web-start-port']
      .map(name => [name, { type: 'string' }]));
    const errors = checkPrivatePorts(parseArgs({ options }).values);
    if (errors.length) {
      for (const error of errors) console.error(error);
      process.exitCode = 1;
    } else {
      console.log('Both private connections point to the configured listener ports.');
    }
  } catch (error) {
    console.error(error.code ? 'Supply numeric values for the supported port options.' : error.message);
    process.exitCode = 1;
  }
}

module.exports = { checkPrivatePorts };
