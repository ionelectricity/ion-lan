'use strict';
// Switch a channel of an iON Smart Relay on or off.
//
//   node switch-channel.js 192.168.1.50 2 on
//   node switch-channel.js 192.168.1.50 2 off --back-to-timetable
//
// The channel is put in manual mode first, so the relay takes the command. With
// --back-to-timetable it returns to its timetable afterwards, which switches it
// to whatever state the timetable says.

const { parseArgs } = require('node:util');

const { IonLanError, RelayMode, RelayVariant, SmartRelay } = require('@ionelectricity/lan');

const USAGE = 'Usage: node switch-channel.js ADDRESS CHANNEL on|off [--passcode 01234567] [--back-to-timetable]';

async function main(argv) {
  let args;
  try {
    const options = { passcode: { type: 'string' }, 'back-to-timetable': { type: 'boolean' } };
    args = parseArgs({ args: argv, allowPositionals: true, options });
  } catch (error) {
    console.error(`${error.message}\n${USAGE}`);
    return 2;
  }
  const [address, channelText, state] = args.positionals;
  const channel = Number(channelText);
  if (args.positionals.length !== 3 || ![1, 2, 3, 4].includes(channel) || !['on', 'off'].includes(state)) {
    console.error(USAGE);
    return 2;
  }

  const relay = new SmartRelay(address, { passcode: args.values.passcode });
  try {
    // A three-phase relay switches all its channels together, so it takes no channel numbers.
    const channels = (await relay.variant()) === RelayVariant.THREE_PHASE ? undefined : channel;
    await relay.setMode(RelayMode.MANUAL, channels);
    const reading = state === 'on' ? await relay.turnOn(channels) : await relay.turnOff(channels);
    console.log(`Channel ${channel} is ${reading.channels[channel - 1].relayOn ? 'on' : 'off'}.`);
    if (args.values['back-to-timetable']) {
      await relay.setMode(RelayMode.TIMETABLE, channels);
      console.log(`Channel ${channel} follows its timetable again.`);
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
