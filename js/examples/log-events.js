'use strict';
// Print an iON Smart Relay's events as they happen, and carry on where it stopped after a restart.
//
//   node log-events.js 192.168.1.50
//   node log-events.js 192.168.1.50 --from-oldest --count 20
//
// The position after the last event printed is saved in a small JSON file
// (--cursor, events-cursor.json by default). The next run starts there, so no
// event is missed or printed twice, even if the program was stopped for a while.
// Stop it with Ctrl+C.

const fs = require('node:fs');
const { parseArgs } = require('node:util');

const { IonLanError, SmartRelay } = require('@ionelectricity/lan');

const USAGE = 'Usage: node log-events.js ADDRESS [--passcode 01234567] [--cursor FILE] [--from-oldest] [--count N]';

const utc = (time) => time.toISOString().replace('T', ' ').slice(0, 19);

function describe(event) {
  const when = utc(event.time);
  switch (event.type) {
    case 'relay_changed': {
      const changes = event.changes.map((c) => `channel ${c.channel} ${c.on ? 'on' : 'off'}`).join(', ');
      return `${when}  relays switched: ${changes || 'no change'}`;
    }
    case 'power_quality_event':
      return `${when}  ${event.kind} on channel ${event.channel}: ${event.voltage.toFixed(1)} V for ${event.duration} s`;
    default: // 'device_event'
      return `${when}  ${event.kind.replaceAll('_', ' ')}`;
  }
}

async function main(argv) {
  let args;
  try {
    const options = {
      passcode: { type: 'string' },
      cursor: { type: 'string', default: 'events-cursor.json' },
      'from-oldest': { type: 'boolean' },
      count: { type: 'string' },
    };
    args = parseArgs({ args: argv, allowPositionals: true, options });
  } catch (error) {
    console.error(`${error.message}\n${USAGE}`);
    return 2;
  }
  const count = args.values.count === undefined ? Infinity : Number(args.values.count);
  if (args.positionals.length !== 1 || !(count > 0)) {
    console.error(USAGE);
    return 2;
  }
  const cursorFile = args.values.cursor;

  let start; // undefined: the events from now on
  if (args.values['from-oldest']) start = { system: 0, powerQuality: 0 };
  else if (fs.existsSync(cursorFile)) start = JSON.parse(fs.readFileSync(cursorFile, 'utf8'));

  const relay = new SmartRelay(args.positionals[0], { passcode: args.values.passcode });
  const events = relay.events({ start });
  const interrupt = () => events.return(); // Ctrl+C ends the loop below, after the last position was saved
  process.once('SIGINT', interrupt);
  let printed = 0;
  try {
    for await (const event of events) {
      console.log(describe(event));
      fs.writeFileSync(cursorFile, JSON.stringify(event.cursor));
      printed += 1;
      if (printed >= count) break;
    }
    return 0;
  } catch (error) {
    if (!(error instanceof IonLanError)) throw error;
    console.log(`Error: ${error.message}`);
    return 1;
  } finally {
    process.off('SIGINT', interrupt);
    relay.close();
  }
}

if (require.main === module) main(process.argv.slice(2)).then((code) => (process.exitCode = code));

module.exports = { main };
