'use strict';
// Print an iON Smart Relay's details, its relay groups and a table of its four channels.
//
//   node read-relay.js 192.168.1.50
//   node read-relay.js 192.168.1.50 --passcode 01234567

const { parseArgs } = require('node:util');

const { IonLanError, SmartRelay } = require('@ionelectricity/lan');

const USAGE = 'Usage: node read-relay.js ADDRESS [--passcode 01234567]';

const fixed = (value, digits, width) => value.toFixed(digits).padStart(width);
const utc = (time) => time.toISOString().replace('T', ' ').slice(0, 19);

async function main(argv) {
  let args;
  try {
    args = parseArgs({ args: argv, allowPositionals: true, options: { passcode: { type: 'string' } } });
  } catch (error) {
    console.error(`${error.message}\n${USAGE}`);
    return 2;
  }
  if (args.positionals.length !== 1) {
    console.error(USAGE);
    return 2;
  }

  const relay = new SmartRelay(args.positionals[0], { passcode: args.values.passcode });
  try {
    const info = await relay.info();
    const reading = await relay.read();
    const details = `firmware ${info.firmwareVersion || '?'}, measuring chip ${info.controllerVersion || '?'}`;
    console.log(`Relay ${info.serialNumber} (${details}) at ${relay.url}`);
    console.log(`Measured at ${utc(reading.time)} UTC${reading.stale ? ' (stale)' : ''}\n`);
    for (const g of reading.groups) {
      const mode = g.mode + (g.modeCause ? ` (${g.modeCause})` : '');
      const notes = [...(g.locked ? ['locked'] : []), ...(g.modePending ? [`to ${g.modePending}`] : [])];
      const extra = notes.length > 0 ? ` [${notes.join(', ')}]` : '';
      const channels = `channel${g.channels.length > 1 ? 's' : ''} ${g.channels.join(', ')}`;
      console.log(`Group ${g.group}: ${channels}, ${g.on ? 'on' : 'off'}, ${mode}${extra}`);
    }
    console.log('\nChannel  Group  Relay  Voltage   Current     Power    Imported');
    for (const c of reading.channels) {
      const state = (c.relayOn ? 'on' : 'off').padEnd(5);
      console.log(
        `${String(c.channel).padStart(7)}  ${String(c.group).padStart(5)}  ${state} ${fixed(c.voltage, 1, 7)} V ` +
          `${fixed(c.current, 2, 7)} A ${fixed(c.activePower, 0, 7)} W ${fixed(c.energyImported / 1000, 1, 8)} kWh`,
      );
    }
    console.log(`\nTotal: ${reading.activePower.toFixed(0)} W`);
    return 0;
  } catch (error) {
    if (!(error instanceof IonLanError)) throw error;
    console.log(`Error: ${error.message}`);
    return 1;
  } finally {
    relay.close();
  }
}

if (require.main === module) main(process.argv.slice(2)).then((code) => (process.exitCode = code));

module.exports = { main };
