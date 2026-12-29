import '@fontsource/roboto/400.css';
import '@fontsource/roboto/500.css';
import '@fontsource/roboto/700.css';
import '@fontsource/roboto-mono/400.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { connect, setTheme, stopHold, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';
import './style.css';

setTheme(useStore.getState().theme);
window.addEventListener('blur', stopHold); // losing the window while a button is held must stop the motion
if (TOUCHSCREEN) {
  const { classList } = document.documentElement;
  classList.add('touch');
  // A long touch would open the browser's own menu.
  document.addEventListener('contextmenu', (e) => e.preventDefault());
  // Many touchscreens also pretend to be a mouse, whose pointer would stay in the picture.
  for (const event of ['pointermove', 'pointerdown'] as const) {
    document.addEventListener(event, (e) => classList.toggle('mouse', e.pointerType === 'mouse'), true);
  }
}
connect();
createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);
