'use strict';
// Switch a relay group of an iON Smart Relay on or off.
//
//   node switch-group.js 192.168.1.50 2 on
//   node switch-group.js 192.168.1.50 2 off --back-to-schedule
//
// A relay switches its channels in groups (as an installer set them up; as the
// relay leaves the factory, each channel is a group of its own). The group is
// put in manual override first, so the relay takes the command. With
// --back-to-schedule it returns to its schedule afterwards, which switches it to
// whatever state the schedule says. A locked group (a protection tripped, or it
// was switched by hand on the panel) is left alone unless --release is given.

const { parseArgs } = require('node:util');

const { IonLanError, RelayMode, SmartRelay } = require('@ionelectricity/lan');

const USAGE =
  'Usage: node switch-group.js ADDRESS GROUP on|off [--passcode 01234567] [--release] [--back-to-schedule]';

async function main(argv) {
  let args;
  try {
    const options = {
      passcode: { type: 'string' },
      release: { type: 'boolean' },
      'back-to-schedule': { type: 'boolean' },
    };
    args = parseArgs({ args: argv, allowPositionals: true, options });
  } catch (error) {
    console.error(`${error.message}\n${USAGE}`);
    return 2;
  }
  const [address, groupText, state] = args.positionals;
  const number = Number(groupText);
  if (args.positionals.length !== 3 || ![1, 2, 3, 4].includes(number) || !['on', 'off'].includes(state)) {
    console.error(USAGE);
    return 2;
  }

  const relay = new SmartRelay(address, { passcode: args.values.passcode });
  try {
    const group = (await relay.read()).group(number);
    console.log(`Group ${group.group} (channels ${group.channels.join(', ')}) is in ${group.mode}.`);
    if (group.locked && !args.values.release) {
      console.log('It is locked. Check the installation, then run again with --release.');
      return 1;
    }
    await relay.setMode(RelayMode.MANUAL_OVERRIDE, number); // also releases a locked group
    const reading = state === 'on' ? await relay.turnOn(number) : await relay.turnOff(number);
    console.log(`Group ${number} is ${reading.group(number).on ? 'on' : 'off'}.`);
    if (args.values['back-to-schedule']) {
      await relay.setMode(RelayMode.SCHEDULE, number);
      console.log(`Group ${number} follows its schedule again.`);
    }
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
