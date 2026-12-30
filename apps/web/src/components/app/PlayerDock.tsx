import { useEffect, useRef, useState, type ReactNode } from "react";

import type { Segment } from "../../api/client";
import { formatTimestamp } from "../../lib/workflow";

const STORAGE_KEY = "dubforge.playerDock.collapsed";

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function writeCollapsed(value: boolean) {
  try {
    window.localStorage.setItem(STORAGE_KEY, value ? "1" : "0");
  } catch {
    // private mode or blocked storage: the choice just won't survive a reload
  }
}

// The players float at the top of the video's card while the reviewer works through the
// stages below (progress, exports, transcript), so the picture is always next to the line
// being checked. Collapsing keeps a slim bar with play/pause and the current line; the
// videos stay mounted, so playback carries on while collapsed.
export function PlayerDock({
  active,
  playing,
  track,
  onTogglePlay,
  split,
  children,
}: {
  active: Segment | undefined;
  playing: boolean;
  /** the track the play button acts on: the one playing, else the one used last */
  track: "original" | "dub";
  onTogglePlay: () => void;
  /** true when the original and the dub sit side by side */
  split: boolean;
  children: ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const dock = useRef<HTMLDivElement>(null);

  // the transcript window sizes itself to the room the dock leaves on screen
  useEffect(() => {
    const el = dock.current;
    const host = el?.parentElement;
    if (!el || !host) return;
    const publish = () =>
      host.style.setProperty("--dock-h", `${el.offsetHeight}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(el);
    return () => {
      observer.disconnect();
      host.style.removeProperty("--dock-h");
    };
  }, []);

  function toggle() {
    setCollapsed((current) => {
      writeCollapsed(!current);
      return !current;
    });
  }

  return (
    <div
      ref={dock}
      className={`dock${collapsed ? " dock-collapsed" : ""}`}
      role="region"
      aria-label="Video players"
    >
      <div className="dock-bar">
        <button
          type="button"
          className="btn btn-sm btn-primary dock-play"
          aria-label={`${playing ? "Pause" : "Play"} ${track === "dub" ? "the dub" : "the original video"}`}
          onClick={onTogglePlay}
        >
          {playing ? "❚❚" : "▶"}
        </button>
        <span className="dock-track">
          {track === "dub" ? "Dub" : "Original"}
        </span>
        <p className="dock-now" aria-live="polite">
          {active ? (
            <>
              <b>
                Line {active.index + 1} · {formatTimestamp(active.start_ms)}
              </b>{" "}
              {active.translated_text ?? active.text}
            </>
          ) : (
            <span className="dock-hint">
              Press play, or pick a line's time in the transcript to jump to it.
            </span>
          )}
        </p>
        <button
          type="button"
          className="btn btn-sm btn-quiet dock-toggle"
          aria-expanded={!collapsed}
          onClick={toggle}
        >
          {collapsed ? "Show video ▾" : "Hide video ▴"}
        </button>
      </div>
      <div
        className={`dock-body${split ? " dock-split" : ""}`}
        hidden={collapsed}
      >
        {children}
      </div>
    </div>
  );
}
