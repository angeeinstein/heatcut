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
// A long touch would open the browser's own menu.
if (TOUCHSCREEN) document.addEventListener('contextmenu', (e) => e.preventDefault());
connect();
createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);
