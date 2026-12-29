/**
 * The machine's own touchscreen opens HeatCut with ?screen=touch (ansible/roles/touchscreen). There
 * is no keyboard, no other window and no file dialog. Any browser can try it with this address.
 */
const params = new URLSearchParams(location.search);

export const TOUCHSCREEN = params.get('screen') === 'touch';
export const KEYBOARD_LAYOUT = params.get('keyboard') === 'qwerty' ? 'qwerty' : 'qwertz';
