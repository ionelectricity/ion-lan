'use strict';
// Print each new reading of the meter a HANblue is plugged into.
//
//   node watch-hanblue.js 192.168.1.60
//   node watch-hanblue.js 192.168.1.60 --count 1
//
// Stop it with Ctrl+C.

const { parseArgs } = require('node:util');

const { HANBLUE_MIN_INTERVAL_SECONDS, HANblue, IonLanError } = require('@ionelectricity/lan');

const USAGE = 'Usage: node watch-hanblue.js ADDRESS [--count N]';

const utc = (time) => time.toISOString().replace('T', ' ').slice(0, 19);
const kwh = (wh) => (wh === null ? '?' : `${(wh / 1000).toFixed(3)} kWh`);

function describe(reading) {
  const when = reading.time === null ? '?' : utc(reading.time);
  const power = reading.activePower === null ? '?' : `${reading.activePower.toFixed(0)} W`;
  const phases = reading.phases
    .filter((p) => p.voltage !== null)
    .map((p) => `L${p.phase} ${p.voltage.toFixed(1)} V`)
    .join('  ');
  const energy = `imported ${kwh(reading.energyImported)}  exported ${kwh(reading.energyExported)}`;
  return `${when}  ${power}  ${energy}  ${phases}`;
}

async function main(argv) {
  let args;
  try {
    args = parseArgs({ args: argv, allowPositionals: true, options: { count: { type: 'string' } } });
  } catch (error) {
    console.error(`${error.message}\n${USAGE}`);
    return 2;
  }
  const count = args.values.count === undefined ? Infinity : Number(args.values.count);
  if (args.positionals.length !== 1 || !(count > 0)) {
    console.error(USAGE);
    return 2;
  }

  const hanblue = new HANblue(args.positionals[0]);
  let readings;
  const interrupt = () => {
    if (readings) readings.return(); // Ctrl+C ends the loop below
    else process.exit(130); // still asking for the read interval: nothing to clean up
  };
  process.once('SIGINT', interrupt);
  let shown = 0;
  try {
    const interval = (await hanblue.info()).readInterval ?? 60;
    console.log(`The HANblue reads the meter every ${interval} s.`);
    readings = hanblue.watch({ intervalSeconds: Math.max(interval, HANBLUE_MIN_INTERVAL_SECONDS) });
    for await (const reading of readings) {
      console.log(describe(reading));
      shown += 1;
      if (shown >= count) break;
    }
    return 0;
  } catch (error) {
    if (!(error instanceof IonLanError)) throw error;
    console.log(`Error: ${error.message}`);
    return 1;
  } finally {
    process.off('SIGINT', interrupt);
    hanblue.close();
  }
}

if (require.main === module) main(process.argv.slice(2)).then((code) => (process.exitCode = code));

module.exports = { main };
