// Choosing a file: from the device whose browser this is, or from a USB stick in HeatCut's computer.
import { useEffect, useState } from 'react';
import { mdiAlertOutline, mdiArrowLeft, mdiFileOutline, mdiFolderOutline, mdiFolderSearchOutline, mdiUsbFlashDriveOutline } from '@mdi/js';
import { create } from 'zustand';
import type { UsbFolder, UsbStick } from './api';
import { get, usbFile } from './api';
import { Dialog, Icon, day } from './parts';
import { showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

interface Request { endings: string[]; answer: (file: File) => void }

const useRequest = create<{ request: Request | null }>(() => ({ request: null }));
const close = () => useRequest.setState({ request: null });

/** `endings` like ".step,.stp". Without a USB stick at HeatCut, the browser asks for the file right away. */
export function pickFile(endings: string, answer: (file: File) => void): void {
  const request = { endings: endings.split(','), answer };
  if (TOUCHSCREEN || useStore.getState().live?.usb.length) useRequest.setState({ request });
  else pickHere(request);
}

const fits = (name: string, endings: string[]) => endings.some((ending) => name.toLowerCase().endsWith(ending));

function pickHere({ endings, answer }: Request): void {
  const input = Object.assign(document.createElement('input'), { type: 'file' });
  // Phones and tablets do not know these kinds of files and might not let one choose them.
  if (!matchMedia('(pointer: coarse)').matches) input.accept = endings.join(',');
  input.onchange = () => {
    const file = input.files?.[0];
    if (!file) return;
    if (fits(file.name, endings)) answer(file);
    else showError(`This file cannot be used here. Choose one that ends in ${endings.join(' or ')}.`);
  };
  input.click();
}

/** Belongs once on the page. */
export function FilePicker() {
  const request = useRequest((s) => s.request);
  return request && <Picker request={request} />;
}

function Picker({ request }: { request: Request }) {
  const sticks = useStore((s) => s.live?.usb) ?? [];
  const [chosen, setChosen] = useState<string | null>(null);
  const usable = sticks.filter((s) => !s.problem);
  // With a single stick there is nothing to choose.
  const stick = usable.find((s) => s.id === chosen) ?? (usable.length === 1 ? usable[0] : undefined);
  return (
    <Dialog title="Open a file" onClose={close}>
      {!TOUCHSCREEN && (
        <button className="btn" onClick={() => { close(); pickHere(request); }}><Icon path={mdiFolderSearchOutline} />Choose a file on this device</button>
      )}
      {sticks.filter((s) => s.problem).map((s) => (
        <p key={s.id} className="row"><span className="heat"><Icon path={mdiAlertOutline} /></span><span>USB stick {s.name}: {s.problem}</span></p>
      ))}
      {!sticks.length && <p>{TOUCHSCREEN ? 'Plug a USB stick into the computer of the cutter.' : 'The USB stick was pulled out.'} It shows up here by itself.</p>}
      {stick ? <Browse key={stick.id} stick={stick} request={request} onBack={usable.length > 1 ? () => setChosen(null) : undefined} /> : usable.length > 0 && (
        <div className="files">
          {usable.map((s) => <button key={s.id} className="li" onClick={() => setChosen(s.id)}><Icon path={mdiUsbFlashDriveOutline} /><span className="name">{s.name}</span></button>)}
        </div>
      )}
    </Dialog>
  );
}

const size = (bytes: number) => (bytes < 1e6 ? `${Math.max(1, Math.round(bytes / 1e3))} kB` : `${(bytes / 1e6).toFixed(1)} MB`);

function Browse({ stick, request, onBack }: { stick: UsbStick; request: Request; onBack?: () => void }) {
  const [path, setPath] = useState<string[]>([]);
  const [content, setContent] = useState<UsbFolder | null>(null);
  const [problem, setProblem] = useState('');
  const [reading, setReading] = useState(false);
  const folder = path.join('/');
  useEffect(() => {
    let current = true;
    setContent(null);
    setProblem('');
    get<UsbFolder>(`/usb/${stick.id}?folder=${encodeURIComponent(folder)}`).then(
      (found) => { if (current) setContent(found); },
      (error: Error) => { if (current) setProblem(error.message); },
    );
    return () => { current = false; };
  }, [stick.id, folder]);

  const open = async (name: string) => {
    setReading(true);
    try {
      const file = await usbFile(stick.id, [...path, name].join('/'), name);
      // Closed in the meantime: the file is not wanted any more.
      if (useRequest.getState().request !== request) return;
      close();
      request.answer(file);
    } catch (error) {
      showError(error);
      setReading(false);
    }
  };
  const files = content?.files.filter((file) => fits(file.name, request.endings)) ?? [];
  const back = path.length ? () => setPath(path.slice(0, -1)) : onBack;
  return (
    <div>
      <div className="row" style={{ minHeight: 44 }}>
        {back ? <button className="ib" aria-label="Back" onClick={back}><Icon path={mdiArrowLeft} /></button> : <Icon path={mdiUsbFlashDriveOutline} />}
        <span className="name">{path.at(-1) ?? `USB stick ${stick.name}`}</span>
      </div>
      <div className="files" aria-busy={reading}>
        {content?.folders.map((name) => (
          <button key={name} className="li" disabled={reading} onClick={() => setPath([...path, name])}><Icon path={mdiFolderOutline} /><span className="name">{name}</span></button>
        ))}
        {files.map((file) => (
          <button key={file.name} className="li" disabled={reading} onClick={() => open(file.name)}>
            <Icon path={mdiFileOutline} />
            <span className="name">{file.name}<br /><span className="mut small">{size(file.size)}{file.changed ? `, ${day(file.changed)}` : ''}</span></span>
          </button>
        ))}
      </div>
      <p role="status" className={problem ? 'er pad' : 'mut pad'}>
        {problem || (reading ? 'Reading the file…' : !content ? 'Looking at the USB stick…'
          : !content.complete ? 'There is more in this folder than can be shown. Put your files into a smaller folder.'
          : files.length ? '' : `No files here that end in ${request.endings.join(' or ')}.`)}
      </p>
    </div>
  );
}
