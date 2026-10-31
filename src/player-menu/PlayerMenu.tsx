import { useEffect, useRef, useState } from 'react';
import './player-menu.css';

/**
 * One player menu for every output: a PC's output window, a cast tab, and the
 * layout the Pi's native menu draws. A TV menu: one top row, a progress bar
 * only while something loads, the show on one line, big tiles moved between
 * with the arrow keys, and pop-ups that answer in a word.
 */
export interface MenuTile { id: string; icon: string; label: string; confirm?: { title: string; detail: string } }
export interface MenuPopup { kind: 'info' | 'ok' | 'bad' | 'warn'; title: string; detail?: string; lines?: string[]; onYes?: () => void }

export function PlayerMenu({ name, link, linked, detail, show, progress, tiles, columns = 4, onAction, info, popup, onPopupClose }: {
  /** The output or device this menu belongs to. */
  name: string;
  /** Its connection, in a word or two, and whether it is good. */
  link: string; linked: boolean;
  /** One more fact for the top row: a resolution, a player version. */
  detail?: string;
  /** The show line: what plays and its state. */
  show?: string;
  progress?: { title: string; percent?: number; detail: string } | null;
  tiles: MenuTile[]; columns?: number;
  onAction: (id: string) => void;
  /** The details behind the info tile. */
  info: string[];
  popup?: MenuPopup | null; onPopupClose?: () => void;
}) {
  const grid = useRef<HTMLDivElement>(null), dialog = useRef<HTMLDivElement>(null);
  const [asking, setAsking] = useState<MenuPopup | null>(null);
  const shown = popup ?? asking;
  // The first tile is chosen when the menu opens, so Enter plays at once.
  useEffect(() => { if (!shown) (grid.current?.querySelector('button') as HTMLButtonElement | null)?.focus(); }, [shown]);
  useEffect(() => { if (shown) (dialog.current?.querySelector('[data-default]') as HTMLButtonElement | null)?.focus(); }, [shown]);
  const close = () => { setAsking(null); onPopupClose?.(); };
  const press = (tile: MenuTile) => {
    if (tile.id === 'info') setAsking({ kind: 'info', title: 'Output info', lines: info });
    else if (tile.confirm) setAsking({ kind: 'warn', title: tile.confirm.title, detail: tile.confirm.detail, onYes: () => { setAsking(null); onAction(tile.id); } });
    else onAction(tile.id);
  };
  const move = (event: React.KeyboardEvent) => {
    const step = ({ ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns, ArrowDown: columns } as Record<string, number>)[event.key];
    if (step === undefined) return;
    event.preventDefault();
    if (shown) {
      const choices = [...dialog.current!.querySelectorAll('button')];
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') choices[(choices.indexOf(document.activeElement as HTMLButtonElement) + 1) % choices.length]?.focus();
      return;
    }
    const buttons = [...grid.current!.querySelectorAll('button')], at = buttons.indexOf(document.activeElement as HTMLButtonElement);
    buttons[Math.min(buttons.length - 1, Math.max(0, at < 0 ? 0 : at + step))]?.focus();
  };
  return <div className="player-menu" role="dialog" aria-label={`${name} menu`} onKeyDown={move}>
    <header className="player-menu-top">
      <strong className="player-menu-brand">Aether Map</strong>
      <span className="player-menu-name">{name}</span>
      <span className={linked ? 'player-menu-link is-ok' : 'player-menu-link'}>{linked ? '●' : '○'} {link}</span>
      {detail && <span className="player-menu-detail">{detail}</span>}
    </header>
    {progress && <section className="player-menu-progress" aria-label={progress.title}>
      <strong>{progress.title}</strong>
      <div className="player-menu-bar" role="progressbar" aria-valuenow={progress.percent ?? 0} aria-valuemin={0} aria-valuemax={100}><div style={{ width: `${progress.percent ?? 25}%` }} /></div>
      <span>{progress.detail}</span>
    </section>}
    {show && <p className="player-menu-show">{show}</p>}
    <div ref={grid} className="player-menu-tiles" style={{ gridTemplateColumns: `repeat(${columns}, 1fr)` }}>
      {tiles.map(tile => <button type="button" key={tile.id} onClick={() => press(tile)}><span aria-hidden="true">{tile.icon}</span>{tile.label}</button>)}
    </div>
    <p className="player-menu-keys">Arrows choose · Enter selects · Esc plays the show</p>
    {shown && <div className="player-menu-scrim"><div ref={dialog} className={`player-menu-card is-${shown.kind}`} role="alertdialog" aria-label={shown.title}>
      <span className="player-menu-icon" aria-hidden="true">{{ info: 'i', ok: '✓', bad: '✕', warn: '!' }[shown.kind]}</span>
      <strong>{shown.title}</strong>
      {shown.detail && <p>{shown.detail}</p>}
      {shown.lines?.map(line => <p key={line} className="player-menu-line">{line}</p>)}
      <div className="player-menu-choices">
        {shown.onYes && <button type="button" className="is-yes" onClick={shown.onYes}>Yes</button>}
        {/* No is chosen, so a stray Enter changes nothing. */}
        <button type="button" data-default className={shown.onYes ? 'is-no' : ''} onClick={close}>{shown.onYes ? 'No' : 'OK'}</button>
      </div>
    </div></div>}
  </div>;
}
