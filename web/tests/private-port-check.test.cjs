const assert = require('node:assert/strict');
const test = require('node:test');
const { checkPrivatePorts } = require('../../scripts/check-private-ports.cjs');

const production = { 'api-port': '8080', 'api-target-port': '8080', 'web-port': '8080', 'tunnel-origin-port': '8080' };

test('private port checks accept the actual production and staging connections', () => {
  assert.deepEqual(checkPrivatePorts(production), []);
  assert.deepEqual(checkPrivatePorts({ 'api-port': '8000', 'api-target-port': '8000', 'web-port': '3000', 'tunnel-origin-port': '3000' }), []);
});

test('private port checks reject both mismatches from the 502 rollout', () => {
  const errors = checkPrivatePorts({ ...production, 'api-port': '8000', 'web-port': '3000' });
  assert.equal(errors.length, 2);
  assert.match(errors[0], /Next\.js targets API port 8080/);
  assert.match(errors[1], /Cloudflare targets web port 8080/);
  assert.match(checkPrivatePorts({ ...production, 'web-start-port': '3000' })[0], /web start command/);
});

test('invalid or missing ports fail without printing the submitted value', () => {
  assert.throws(() => checkPrivatePorts({ ...production, 'api-port': '65536' }), /--api-port must be a port/);
  assert.throws(() => checkPrivatePorts({ ...production, 'tunnel-origin-port': undefined }), /--tunnel-origin-port must be a port/);
});
