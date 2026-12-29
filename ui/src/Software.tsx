import { useEffect, useRef, useState } from 'react';
import { mdiContentCopy, mdiDownload, mdiRefresh } from '@mdi/js';
import type { LogPart, UpdateCheck, UpdateStatus } from './api';
import { get, post } from './api';
import { clock, Confirm, day, Icon } from './parts';
import { NeedsPin } from './Pin';
import { PowerButton } from './Power';
import { run, showError, useStore } from './store';
import { TOUCHSCREEN } from './touchscreen';

const busy = (state: string) => state === 'requested' || state === 'running';
const plural = (count: number) => (count === 1 ? '1 change' : `${count} changes`);

export function Software() {
  const update = useStore((s) => s.update);
  const [version, setVersion] = useState('');
  useEffect(() => { get<{ version: string }>('/health').then((health) => setVersion(health.version), () => undefined); }, []);
  const { commit, date, branch } = update?.installed ?? {};
  return (
    <>
      <div className="sr">
        <span style={{ flex: 1, minWidth: 180 }}>
          Installed version
          {date && <><br /><span className="mut small">{new Date(date).toLocaleString()}{branch && `, branch ${branch}`}</span></>}
        </span>
        <span className="n">{version}{commit && ` (${commit.slice(0, 7)})`}</span>
      </div>
      {update?.restart_needed && (
        <div className="sr" role="status">
          <span style={{ flex: 1, minWidth: 180 }}>
            <span className="heat">A restart is needed</span><br />
            <span className="mut small">A system package was updated. It takes effect after a restart of the computer that runs HeatCut.</span>
          </span>
          <PowerButton action="restart" />
        </div>
      )}
      {update ? <Update update={update} /> : <div className="sr mut">Updates from here work only where HeatCut was installed with its installer.</div>}
    </>
  );
}

function Update({ update }: { update: UpdateStatus }) {
  const online = useStore((s) => s.online);
  const { check } = update;
  const [confirming, setConfirming] = useState(false);
  const [shown, setShown] = useState(false);
  const updating = busy(update.state);
  const checking = busy(check.state);
  const found = check.state === 'done' && check.count > 0;
  const failed = update.state === 'failed';
  const running = update.state === 'running';
  // The log of an earlier update stays folded, so that it does not look like a running one. Only
  // a failure that one has just watched leaves it open.
  const wasRunning = useRef(false);
  useEffect(() => {
    if (running) setShown(false);
    else if (wasRunning.current && failed) setShown(true);
    wasRunning.current = running;
  }, [running, failed]);
  const logOpen = shown || running;

  const about = check.state === 'failed' ? check.message
    : check.state !== 'done' ? 'Look for a newer version on the internet.'
    : `Checked: ${day(check.checked_at!)}`;
  return (
    <>
      {!updating && (
        <div className="sr">
          <span style={{ flex: 1, minWidth: 180 }}>
            {checking ? 'Checking for updates…' : found ? `An update with ${plural(check.count)} is available` : check.state === 'done' ? 'HeatCut is up to date' : 'Updates'}
            <br /><span className={check.state === 'failed' ? 'er small' : 'mut small'}>{about}</span>
          </span>
          <button className="btn" disabled={!online || checking} onClick={() => run(() => post('/update/check'))}>
            <Icon path={mdiRefresh} />Check for updates
          </button>
          {(found || failed) && (
            <button className="btn pri" disabled={!online || checking} onClick={() => setConfirming(true)}>
              <Icon path={mdiDownload} /><NeedsPin />{found ? 'Install update' : 'Try again'}
            </button>
          )}
        </div>
      )}
      {!updating && found && <Changes key={check.checked_at} count={check.count} />}
      {update.state !== 'idle' && (
        <div className="sr" role="status">
          {updating ? <Progress update={update} online={online} /> : (
            <span style={{ flex: 1, minWidth: 180 }}>
              Last update{update.finished_at !== null && `: ${day(update.finished_at)}`}
              <br /><span className={failed ? 'er small' : 'ok small'}>{update.message}</span>
            </span>
          )}
          {!running && update.started_at !== null && (
            <button className="btn txt" aria-expanded={shown} onClick={() => setShown(!shown)}>{shown ? 'Hide log' : 'Show log'}</button>
          )}
        </div>
      )}
      {logOpen && update.started_at !== null && (
        <Log run={update.started_at} title={running ? 'Log of the running update' : `Log of the last update, started: ${day(update.started_at)}`} />
      )}
      {confirming && (
        <Confirm
          title="Install the update?" action="Install update"
          text="This takes a few minutes. The machine cannot be used until it is finished, and HeatCut restarts by itself. Settings and projects are kept."
          onYes={() => run(() => post('/update'))} onClose={() => setConfirming(false)}
        />
      )}
    </>
  );
}

function Progress({ update, online }: { update: UpdateStatus; online: boolean }) {
  const { step, step_number: number, step_count: count } = update;
  const name = !online ? 'HeatCut is restarting…' : update.state === 'requested' ? 'Starting the update…' : step || 'Updating…';
  return (
    <div style={{ flex: 1, minWidth: 0 }}>
      <div className="row" style={{ marginBottom: 8 }}>
        <span className="name">{name}</span>
        <span className="mut n small">{count > 0 && number > 0 && `Step ${Math.min(number, count)} of ${count}`}{update.elapsed > 0 && ` · ${clock(update.elapsed)}`}</span>
      </div>
      {/* Without a value, the bar only shows that something is happening. */}
      <progress aria-label="Update" max={count || 1} value={count > 0 && number > 0 ? Math.min(number, count) : undefined} />
    </div>
  );
}

function Changes({ count }: { count: number }) {
  const [commits, setCommits] = useState<UpdateCheck['commits']>([]);
  useEffect(() => { get<UpdateCheck>('/update/check').then((check) => setCommits(check.commits), showError); }, []);
  return (
    <ul className="changes" aria-label="What is new">
      {commits.map((c) => (
        <li key={c.commit}><span style={{ flex: 1, minWidth: 0 }}>{c.subject}</span><span className="mut small n">{new Date(c.date).toLocaleDateString()}</span></li>
      ))}
      {commits.length > 0 && count > commits.length && <li className="mut">and {plural(count - commits.length)} before these</li>}
    </ul>
  );
}

/** Everything the update printed. Follows new lines, unless one has scrolled up to read. */
function Log({ run: started, title }: { run: number; title: string }) {
  const [text, setText] = useState('');
  const box = useRef<HTMLPreElement>(null);
  const follow = useRef(true);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let closed = false;
    let offset = 0;
    setText('');
    const load = async () => {
      let more = false;
      try {
        const part = await get<LogPart>(`/update/log?run=${started}&offset=${offset}`);
        if (closed) return;
        if (part.run === started && part.text) {
          more = true;
          offset = part.offset;
          setText((before) => before + part.text);
        }
      } catch {
        // HeatCut restarts during an update. The log goes on afterwards.
      }
      if (!closed) timer = setTimeout(load, more ? 300 : 1000);
    };
    void load();
    return () => { closed = true; clearTimeout(timer); };
  }, [started]);

  useEffect(() => {
    if (follow.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [text]);

  // The clipboard of the browser needs https, which HeatCut does not have.
  const copy = () => {
    getSelection()!.selectAllChildren(box.current!);
    document.execCommand('copy');
    getSelection()!.removeAllRanges();
  };
  return (
    <>
      <div className="sr" style={{ minHeight: 0, padding: '4px 4px 4px 16px' }}>
        <span className="mut" style={{ flex: 1 }}>{title}</span>
        {!TOUCHSCREEN && <button className="btn txt" onClick={copy}><Icon path={mdiContentCopy} />Copy log</button>}
      </div>
      <pre
        ref={box} className="log" tabIndex={0} aria-label={title}
        onScroll={(e) => { const b = e.currentTarget; follow.current = b.scrollHeight - b.scrollTop - b.clientHeight < 30; }}
      >{text}</pre>
    </>
  );
}
