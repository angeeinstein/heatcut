// The text editor for G-code, with line numbers, search and undo.
import { useEffect, useRef, useState } from 'react';
import { mdiAlertOutline, mdiCheckCircleOutline, mdiClose, mdiCodeTags, mdiContentSave } from '@mdi/js';
import { defaultKeymap, history, historyKeymap } from '@codemirror/commands';
import { HighlightStyle, StreamLanguage, syntaxHighlighting } from '@codemirror/language';
import { highlightSelectionMatches, search, searchKeymap } from '@codemirror/search';
import { EditorState } from '@codemirror/state';
import {
  EditorView, drawSelection, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers,
} from '@codemirror/view';
import { tags } from '@lezer/highlight';
import type { Job, JobSpec } from './api';
import { post } from './api';
import { Dialog, Icon, clock, StopButton } from './parts';

const gcode = StreamLanguage.define({
  token(stream) {
    if (stream.eatSpace()) return null;
    if (stream.match(/^;.*/) || stream.match(/^\([^)]*\)?/)) return 'comment';
    if (stream.match(/^[GM]\s*\d+(\.\d+)?/i)) return 'keyword';
    if (stream.match(/^[FSP]\s*[+-]?[\d.]+/i)) return 'number';
    if (stream.match(/^[A-Z]\s*[+-]?[\d.]+/i)) return 'atom';
    stream.next();
    return null;
  },
});

const look = [
  EditorView.theme({
    '&': { color: 'var(--t)', backgroundColor: 'transparent' },
    '.cm-scroller': { fontFamily: '"Roboto Mono", monospace', lineHeight: '1.6' },
    '.cm-content': { caretColor: 'var(--t)' },
    '.cm-cursor': { borderLeftColor: 'var(--t)' },
    '.cm-gutters': { backgroundColor: 'var(--p)', color: 'var(--m)', border: '0' },
    '.cm-activeLine, .cm-activeLineGutter': { backgroundColor: 'var(--acs)' },
    '&.cm-focused .cm-selectionBackground, .cm-selectionBackground': { backgroundColor: 'var(--l2) !important' },
    '.cm-panels': { backgroundColor: 'var(--h)', color: 'var(--t)' },
    '.cm-textfield, .cm-button': { background: 'var(--b)', color: 'var(--t)', border: '1px solid var(--l2)' },
  }),
  syntaxHighlighting(HighlightStyle.define([
    { tag: tags.keyword, color: 'var(--act)' },
    { tag: tags.number, color: 'var(--hot)' },
    { tag: tags.comment, color: 'var(--m)', fontStyle: 'italic' },
  ])),
  gcode,
  lineNumbers(),
];

export function CodeText({ text }: { text: string }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({ doc: text, extensions: [look, EditorState.readOnly.of(true), EditorView.editable.of(false)] }),
    });
    return () => view.destroy();
  }, [text]);
  return <div ref={host} style={{ height: '100%' }} />;
}

type Verdict = { ok: boolean; text: string; line: number | null } | null;

/** Checks the program while it is typed. Saving is always possible, cutting only without errors. */
export function CodeEditor({ spec, text, onSave, onClose }: {
  spec: JobSpec; text: string; onSave: (gcode: string) => void; onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const editor = useRef<EditorView | null>(null);
  const [now, setNow] = useState(text);
  const [saved, setSaved] = useState(text);
  const [verdict, setVerdict] = useState<Verdict>(null);
  const [leaving, setLeaving] = useState(false);
  const changed = now !== saved;

  const save = () => {
    const current = editor.current!.state.doc.toString();
    if (!current.trim()) return;
    onSave(current);
    setSaved(current);
  };
  const close = () => (changed ? setLeaving(true) : onClose());
  const latest = useRef(save);
  latest.current = save;

  useEffect(() => {
    dialog.current!.showModal();
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: text,
        extensions: [
          look, history(), drawSelection(), highlightActiveLine(), highlightActiveLineGutter(), highlightSelectionMatches(), search({ top: true }),
          keymap.of([{ key: 'Mod-s', preventDefault: true, run: () => { latest.current(); return true; } }, ...searchKeymap, ...historyKeymap, ...defaultKeymap]),
          EditorView.updateListener.of((update) => { if (update.docChanged) setNow(update.state.doc.toString()); }),
          EditorView.contentAttributes.of({ 'aria-label': 'G-code' }),
        ],
      }),
    });
    editor.current = view;
    view.focus();
    return () => view.destroy();
    // The editor keeps its own text after it was opened.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    let current = true;
    setVerdict(null);
    const timer = setTimeout(async () => {
      let result: Verdict;
      try {
        const job = await post<Job>('/job/preview', { ...spec, gcode: now });
        const wrong = job.checks.find((check) => check.level === 'error');
        result = {
          ok: !wrong, text: wrong?.text ?? `Within all limits. Cutting takes about ${clock(job.cutting_time)}.`,
          line: Number(wrong?.text.match(/^Line (\d+):/)?.[1]) || null,
        };
      } catch (error) {
        result = { ok: false, text: error instanceof Error ? error.message : String(error), line: null };
      }
      if (current) setVerdict(result);
    }, 400);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [now, spec]);

  const show = (number: number) => {
    const view = editor.current!;
    const line = view.state.doc.line(Math.min(number, view.state.doc.lines));
    view.dispatch({ selection: { anchor: line.from }, effects: EditorView.scrollIntoView(line.from, { y: 'center' }) });
    view.focus();
  };

  return (
    <dialog ref={dialog} className="panel dialog full" aria-label="Edit G-code" onCancel={(e) => { e.preventDefault(); close(); }}>
      <header className="ph" style={{ flex: 'none' }}>
        <Icon path={mdiCodeTags} /><h2 className="name">{spec.name}{changed ? ' *' : ''}</h2>
        <button className="btn" disabled={!changed || !now.trim()} onClick={save}><Icon path={mdiContentSave} />Save</button>
        <button className="btn pri" disabled={!now.trim()} onClick={() => { if (changed) save(); onClose(); }}>Save and close</button>
        <button className="ib" aria-label="Close the editor" onClick={close}><Icon path={mdiClose} /></button>
      </header>
      <div className="text" ref={host} />
      <div className="row pad bt" role="status" style={{ minHeight: 58 }}>
        {verdict ? (
          <>
            <span className={verdict.ok ? 'ok' : 'er'}><Icon path={verdict.ok ? mdiCheckCircleOutline : mdiAlertOutline} /></span>
            <span style={{ flex: 1, minWidth: 0 }}>{verdict.text}</span>
            {verdict.line && <button className="btn" onClick={() => show(verdict.line!)}>Go to line {verdict.line}</button>}
          </>
        ) : <span className="mut">Checking…</span>}
      </div>
      {leaving && (
        <Dialog title="Save your changes?" onClose={() => setLeaving(false)}>
          <p>The G-code has changes that are not saved.</p>
          <div className="row">
            <span className="sp" />
            <button className="btn txt" onClick={() => setLeaving(false)}>Back</button>
            <button className="btn" onClick={onClose}>Discard</button>
            <button className="btn pri" disabled={!now.trim()} onClick={() => { save(); onClose(); }}>Save</button>
          </div>
        </Dialog>
      )}
      <StopButton />
    </dialog>
  );
}
