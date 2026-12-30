import { useEffect, useRef, useState, type RefObject } from "react";

import {
  exportDownloadUrl,
  type ExportJob,
  type ExportKind,
  type Segment,
} from "../../api/client";
import { playableDubKinds } from "../../lib/workflow";

// Plays the finished dub (the exported MP4 with the dubbed track, or the MP3) and tells
// the transcript which line is playing. Only exports can be played: the API serves no
// other media files. Lives in the PlayerDock next to the original.
export function DubPlayer({
  jobs,
  segments,
  mediaRef,
  onActive,
  onPlayingChange,
}: {
  jobs: Partial<Record<ExportKind, ExportJob>>;
  segments: Segment[];
  mediaRef: RefObject<HTMLMediaElement | null>;
  onActive: (segmentId: string | null) => void;
  /** reports play/stop, so the dock's play button can control the dub too */
  onPlayingChange: (playing: boolean) => void;
}) {
  const ready = playableDubKinds(jobs);
  const [chosen, setChosen] = useState<ExportKind | null>(null);
  const kind = chosen && ready.includes(chosen) ? chosen : ready[0];
  const job = kind ? jobs[kind] : undefined;

  const frame = useRef(0);
  useEffect(() => () => cancelAnimationFrame(frame.current), []);

  // switching Video/Audio, a re-export, or the dub going away unmounts the element
  // without a pause event, so say it stopped rather than leave the dock thinking it plays
  const src = job ? exportDownloadUrl(job.id) : null;
  const reportPlaying = useRef(onPlayingChange);
  reportPlaying.current = onPlayingChange;
  useEffect(() => () => reportPlaying.current(false), [src, kind]);

  if (!job || !kind || !src) return null;

  const stale = segments.some(
    (s) =>
      s.artifact && new Date(s.artifact.updated_at) > new Date(job.updated_at),
  );

  function tick() {
    const el = mediaRef.current;
    if (!el) return;
    const ms = el.currentTime * 1000;
    const hit = segments.find((s) => ms >= s.start_ms && ms < s.end_ms);
    onActive(hit?.id ?? null);
  }
  function loop() {
    tick();
    frame.current = requestAnimationFrame(loop);
  }
  function stop() {
    cancelAnimationFrame(frame.current);
    tick();
  }

  const events = {
    onPlay: () => {
      onPlayingChange(true);
      cancelAnimationFrame(frame.current);
      loop();
    },
    onPause: () => {
      onPlayingChange(false);
      stop();
    },
    onEnded: () => {
      onPlayingChange(false);
      stop();
    },
    onSeeked: tick,
    onTimeUpdate: tick,
  };

  return (
    <div className="dock-pane player">
      <div className="player-head">
        <span className="dock-label">Dub</span>
        {ready.length > 1 && (
          <div className="seg" role="group" aria-label="Preview format">
            {ready.map((k) => (
              <button
                key={k}
                type="button"
                className={k === kind ? "seg-on" : undefined}
                aria-pressed={k === kind}
                onClick={() => setChosen(k)}
              >
                {k === "mp4" ? "Video" : "Audio"}
              </button>
            ))}
          </div>
        )}
      </div>

      {kind === "mp4" ? (
        <video
          key={src}
          ref={mediaRef as RefObject<HTMLVideoElement>}
          className="player-video"
          src={src}
          controls
          playsInline
          preload="metadata"
          {...events}
        />
      ) : (
        <audio
          key={src}
          ref={mediaRef as RefObject<HTMLAudioElement>}
          className="player-audio"
          src={src}
          controls
          preload="metadata"
          {...events}
        />
      )}

      {stale && (
        <p className="player-stale" role="status">
          You've changed lines since this export was built. Export again to hear
          the latest.
        </p>
      )}
    </div>
  );
}
