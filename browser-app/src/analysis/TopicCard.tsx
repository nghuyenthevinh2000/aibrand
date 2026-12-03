import { IonIcon } from '@ionic/react';
import { pause, play } from 'ionicons/icons';
import React, { useEffect, useRef, useState } from 'react';

import { useLocale } from '../locales';

import {
  copyToClipboard,
  formatCompact,
  formatNumber,
  getEmbedUrl,
  getTopicReelUrl,
  inferPlatform,
  PLATFORM_LABELS,
} from './format';
import type { Topic } from './types';

export type AnalysisSection = {
  group: 'transcript' | 'viral';
  label: string;
  body: React.ReactNode;
};

export function splitTeleprompterLines(text: string): string[] {
  const out: string[] = [];
  const pushWords = (chunk: string) => {
    const words = chunk.trim().split(/\s+/).filter(Boolean);
    if (words.length <= 12) {
      if (words.length > 0) out.push(words.join(' '));
      return;
    }
    for (let i = 0; i < words.length; i += 10) {
      out.push(words.slice(i, i + 10).join(' '));
    }
  };
  for (const para of text.split(/\r?\n+/)) {
    const trimmed = para.trim();
    if (!trimmed) continue;
    for (const sentence of trimmed.split(/(?<=[.!?…])\s+/)) {
      if (sentence.split(/\s+/).length <= 12) {
        if (sentence.trim()) out.push(sentence.trim());
      } else {
        for (const clause of sentence.split(/(?<=[,;:])\s+/)) {
          pushWords(clause);
        }
      }
    }
  }
  return out;
}

export function estimateSpeakingSeconds(lines: string[], wpm: number): number {
  const words = lines.reduce((sum, line) => sum + line.split(/\s+/).filter(Boolean).length, 0);
  const scale = 150 / Math.max(60, wpm);
  let pauses = 0;
  for (const line of lines) {
    if (/[.!?…]$/.test(line)) pauses += 0.45 * scale;
    else if (/[,;:]$/.test(line)) pauses += 0.2 * scale;
  }
  return Math.max(1, (words / Math.max(60, wpm)) * 60 + pauses);
}

const TeleprompterOverlay: React.FC<{
  text: string;
  title: string;
  onClose: () => void;
}> = ({ text, title, onClose }) => {
  const { t } = useLocale();
  const m = t.analysis;
  const lines = React.useMemo(() => splitTeleprompterLines(text), [text]);
  const [playing, setPlaying] = useState(true);
  const [wpm, setWpm] = useState(150);
  const [fontSize, setFontSize] = useState(32);
  const [activeLineIdx, setActiveLineIdx] = useState(0);
  const [bounds, setBounds] = useState<React.CSSProperties>({});
  const overlayRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const lineRefs = useRef<(HTMLParagraphElement | null)[]>([]);
  const lastLineRef = useRef(0);
  const pauseUntilRef = useRef(0);

  useEffect(() => {
    const updateBounds = () => {
      const container = overlayRef.current?.closest('ion-content');
      if (!container) return;
      const rect = container.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return;
      setBounds({
        top: `${Math.max(0, rect.top)}px`,
        left: `${Math.max(0, rect.left)}px`,
        right: `${Math.max(0, window.innerWidth - rect.right)}px`,
        bottom: `${Math.max(0, window.innerHeight - rect.bottom)}px`,
      });
    };
    updateBounds();
    window.addEventListener('resize', updateBounds);
    return () => window.removeEventListener('resize', updateBounds);
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      } else if (e.key === ' ') {
        e.preventDefault();
        setPlaying((p) => !p);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const syncActiveLine = React.useCallback(() => {
    const el = scrollRef.current;
    if (!el) return 0;
    const focusY = el.scrollTop + el.clientHeight * 0.35;
    let best = 0;
    for (let i = 0; i < lineRefs.current.length; i += 1) {
      const node = lineRefs.current[i];
      if (!node) continue;
      if (node.offsetTop <= focusY) best = i;
      else break;
    }
    setActiveLineIdx(best);
    return best;
  }, []);

  useEffect(() => {
    if (!playing) return;
    let rafId = 0;
    let last = performance.now();
    let carry = 0;
    const totalSec = estimateSpeakingSeconds(lines, wpm);
    const step = (now: number) => {
      const dt = (now - last) / 1000;
      last = now;
      if (now >= pauseUntilRef.current) {
        const el = scrollRef.current;
        if (el) {
          const scrollable = Math.max(0, el.scrollHeight - el.clientHeight);
          const pxPerSec = scrollable > 0 ? scrollable / totalSec : (wpm / 150) * 42;
          carry += pxPerSec * dt;
          if (carry >= 1) {
            const px = Math.floor(carry);
            carry -= px;
            el.scrollTop += px;
            const cur = syncActiveLine();
            if (cur > lastLineRef.current) {
              const prevLine = lines[lastLineRef.current] || '';
              if (/[.!?…]$/.test(prevLine)) {
                pauseUntilRef.current = now + 350 * (150 / wpm);
              }
              lastLineRef.current = cur;
            }
            if (el.scrollTop + el.clientHeight >= el.scrollHeight - 1) {
              setPlaying(false);
              return;
            }
          }
        }
      }
      rafId = window.requestAnimationFrame(step);
    };
    rafId = window.requestAnimationFrame(step);
    return () => window.cancelAnimationFrame(rafId);
  }, [playing, wpm, lines, syncActiveLine]);

  const resetScroll = () => {
    lastLineRef.current = 0;
    pauseUntilRef.current = 0;
    setActiveLineIdx(0);
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  };

  return (
    <div
      ref={overlayRef}
      className="teleprompter-overlay"
      style={bounds}
      role="dialog"
      aria-modal="true"
      aria-label={title || m.teleprompterBtn}
    >
      <div className="teleprompter-bar">
        <div className="teleprompter-controls">
          <button
            type="button"
            className="teleprompter-ctrl-btn play"
            onClick={() => setPlaying((p) => !p)}
            aria-label={playing ? m.teleprompterPause : m.teleprompterPlay}
            title={playing ? m.teleprompterPause : m.teleprompterPlay}
          >
            <IonIcon icon={playing ? pause : play} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="teleprompter-ctrl-btn"
            onClick={resetScroll}
            aria-label={m.teleprompterReset}
            title={m.teleprompterReset}
          >
            ↺
          </button>
          <span className="teleprompter-group" aria-label={m.teleprompterSpeed}>
            <button
              type="button"
              className="teleprompter-ctrl-btn"
              onClick={() => setWpm((s) => Math.max(90, s - 20))}
              aria-label={`${m.teleprompterSpeed} -`}
              title={`${m.teleprompterSpeed} -`}
            >
              −
            </button>
            <span className="teleprompter-val" title={`${wpm} wpm`} aria-label={`${wpm} wpm`}>
              {wpm}
            </span>
            <button
              type="button"
              className="teleprompter-ctrl-btn"
              onClick={() => setWpm((s) => Math.min(270, s + 20))}
              aria-label={`${m.teleprompterSpeed} +`}
              title={`${m.teleprompterSpeed} +`}
            >
              +
            </button>
          </span>
          <span className="teleprompter-group" aria-label={m.teleprompterFontSize}>
            <button
              type="button"
              className="teleprompter-ctrl-btn"
              onClick={() => setFontSize((f) => Math.max(20, f - 4))}
              aria-label={`${m.teleprompterFontSize} -`}
              title={`${m.teleprompterFontSize} -`}
            >
              A−
            </button>
            <span className="teleprompter-val" title={`${fontSize}px`} aria-label={`${fontSize}px`}>
              {fontSize}
            </span>
            <button
              type="button"
              className="teleprompter-ctrl-btn"
              onClick={() => setFontSize((f) => Math.min(64, f + 4))}
              aria-label={`${m.teleprompterFontSize} +`}
              title={`${m.teleprompterFontSize} +`}
            >
              A+
            </button>
          </span>
        </div>
        <button
          type="button"
          className="teleprompter-ctrl-btn close"
          onClick={onClose}
          aria-label={m.teleprompterClose}
          title={m.teleprompterClose}
        >
          ✕
        </button>
      </div>
      <div
        className="teleprompter-stage"
        ref={scrollRef}
        onScroll={syncActiveLine}
        onClick={() => setPlaying((p) => !p)}
      >
        <div className="teleprompter-lines" style={{ fontSize: `${fontSize}px` }}>
          {lines.map((line, i) => (
            <p
              key={i}
              ref={(el) => {
                lineRefs.current[i] = el;
              }}
              className={`teleprompter-line ${i === activeLineIdx ? 'active' : ''}`}
            >
              {line}
            </p>
          ))}
        </div>
      </div>
    </div>
  );
};

export const TranscriptBody: React.FC<{
  transcript?: string;
  noTranscriptText: string;
  labelText: string;
  copiedText: string;
}> = ({ transcript, noTranscriptText, labelText, copiedText }) => {
  const [copied, setCopied] = useState(false);
  const pRef = useRef<HTMLParagraphElement>(null);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, []);

  const text = transcript?.trim();
  if (!text) return <p className="transcript-text">{noTranscriptText}</p>;

  const handleCopy = () => {
    setCopied(true);
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => setCopied(false), 2000);
    void copyToClipboard(text).catch((err) => {
      console.error('Failed to copy transcript:', err);
      if (pRef.current) {
        const range = document.createRange();
        range.selectNodeContents(pRef.current);
        const selection = window.getSelection();
        selection?.removeAllRanges();
        selection?.addRange(range);
      }
    });
  };

  return (
    <p
      ref={pRef}
      className={`transcript-text copyable ${copied ? 'copied' : ''}`}
      title={copied ? copiedText : labelText}
      onClick={handleCopy}
    >
      {transcript}
    </p>
  );
};

type TopicCardProps = {
  topic: Topic;
  index: number;
  copied: boolean;
  copiedEdit?: boolean;
  blocked?: boolean;
  sections: AnalysisSection[];
  onCopy: () => void;
  onCopyEdit?: () => void;
  onAnalyzeVideo?: () => void;
};

export const ReelPlayerBox: React.FC<{
  videoUrl?: string;
  embedUrl: string | null;
  title: string;
}> = ({ videoUrl, embedUrl, title }) => {
  const [mode, setMode] = useState<'video' | 'iframe'>(videoUrl ? 'video' : 'iframe');

  if (!videoUrl && !embedUrl) return null;

  return (
    <div className="reel-player-box">
      {mode === 'video' && videoUrl ? (
        <video
          src={videoUrl}
          controls
          playsInline
          preload="metadata"
          className="reel-video-player"
          onError={() => {
            if (embedUrl) setMode('iframe');
          }}
        />
      ) : embedUrl ? (
        <iframe
          src={embedUrl}
          title={title}
          className="reel-iframe-player"
          scrolling="no"
          frameBorder="0"
          allowFullScreen={true}
          allow="autoplay; clipboard-write; encrypted-media; picture-in-picture; web-share"
          loading="lazy"
        />
      ) : null}
    </div>
  );
};

export const TopicCard: React.FC<TopicCardProps> = ({
  topic,
  index,
  copied,
  copiedEdit = false,
  blocked = false,
  sections,
  onCopy,
  onCopyEdit,
  onAnalyzeVideo,
}) => {
  const { t } = useLocale();
  const m = t.analysis;
  const reelUrl = getTopicReelUrl(topic);
  const platform = inferPlatform(topic, reelUrl);
  const platformLabel = PLATFORM_LABELS[platform] || 'Facebook';
  const embedUrl = getEmbedUrl(reelUrl, platform);
  const transcriptSections = sections.filter((s) => s.group === 'transcript');
  const viralSections = sections.filter((s) => s.group === 'viral');
  const availableTabs: { id: 'transcript' | 'viral'; label: string }[] = [
    ...(transcriptSections.length > 0 ? [{ id: 'transcript' as const, label: m.transcriptTab }] : []),
    ...(viralSections.length > 0 ? [{ id: 'viral' as const, label: m.viralAnalysisTab }] : []),
  ];
  const [selectedTab, setSelectedTab] = useState<'transcript' | 'viral'>(availableTabs[0]?.id ?? 'transcript');
  const activeTab = availableTabs.some((tab) => tab.id === selectedTab) ? selectedTab : availableTabs[0]?.id;
  const activeSections = activeTab === 'viral' ? viralSections : transcriptSections;
  const summaryLabel = availableTabs.length > 1 ? m.transcriptAndViralSummary : availableTabs[0]?.label || m.transcriptAndViralSummary;
  const [teleprompterOpen, setTeleprompterOpen] = useState(false);

  return (
    <article className="topic reel-card">
      <div className="topic-top">
        <div className="reel-meta-left">
          <span className="topic-num">#{index + 1}</span>
          {(topic.author_handle || topic.author_name) && (
            <span className="reel-author">@{topic.author_handle || topic.author_name}</span>
          )}
          <h3 className="reel-title" title={topic.title}>
            {topic.title}
          </h3>
        </div>
        <span className={`source-tag ${topic.generated_by}`}>
          {topic.platform ? platformLabel : topic.generated_by === 'agent' ? 'agent' : m.backupTag}
        </span>
      </div>

      <div className="reel-badges">
        {typeof topic.views === 'number' && topic.views > 0 && (
          <span className="metric-badge views" title={m.viewsTitle(formatNumber(topic.views))}>
            🔥 {m.viewsShort(formatCompact(topic.views))}
          </span>
        )}
        {typeof topic.velocity_per_hour === 'number' && topic.velocity_per_hour > 0 && (
          <span className="metric-badge velocity" title={m.velocityTitle(formatNumber(topic.velocity_per_hour))}>
            ⚡ {formatCompact(topic.velocity_per_hour)}/h
          </span>
        )}
        {topic.matched_query && (
          <span className="metric-badge" title={m.matchedQueryTitle}>
            🔎 {topic.matched_query}
          </span>
        )}
      </div>

      <ReelPlayerBox videoUrl={topic.video_url} embedUrl={embedUrl} title={topic.title || `Reel ${index + 1}`} />

      {availableTabs.length > 0 && (
        <details className="reel-analysis-details">
          <summary className="reel-analysis-summary">
            <span>{summaryLabel}</span>
          </summary>
          <div className="reel-analysis-content">
            <div className="reel-analysis-tabs" role="tablist">
              {availableTabs.map((tab) => {
                const isActive = activeTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    className={`reel-analysis-tab ${isActive ? 'active' : ''}`}
                    onClick={() => setSelectedTab(tab.id)}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>
            <div className="reel-analysis-panel" role="tabpanel">
              {activeSections.map((sec) => (
                <div className="analysis-item" key={sec.label}>
                  <div className="analysis-item-head">
                    <strong>{sec.label}</strong>
                    {activeTab === 'transcript' && topic.transcript?.trim() && (
                      <button
                        type="button"
                        className="teleprompter-launch-btn"
                        onClick={() => setTeleprompterOpen(true)}
                      >
                        ▶ {m.teleprompterBtn}
                      </button>
                    )}
                  </div>
                  {sec.body}
                </div>
              ))}
            </div>
          </div>
        </details>
      )}
      {teleprompterOpen && topic.transcript?.trim() && (
        <TeleprompterOverlay
          text={topic.transcript.trim()}
          title={topic.title || m.teleprompterBtn}
          onClose={() => setTeleprompterOpen(false)}
        />
      )}

      <div className="reel-card-foot">
        <div className="reel-card-foot-left">
          {reelUrl && (
            <a href={reelUrl} target="_blank" rel="noreferrer" className="reel-ext-link">
              {platformLabel} ↗
            </a>
          )}
        </div>
        {onAnalyzeVideo && reelUrl && (
          <button
            type="button"
            className="topic-run-btn"
            disabled={blocked}
            onClick={onAnalyzeVideo}
            aria-label={m.analyzeVideoBtn}
            title={m.analyzeVideoTitle}
          >
            ▶
          </button>
        )}
        {onCopyEdit && (reelUrl || topic.video_url) && (
          <button
            type="button"
            className={`copy-edit-btn ${copiedEdit ? 'copied' : ''}`}
            onClick={onCopyEdit}
            title={m.copyEditTitle}
          >
            {copiedEdit ? m.copiedEditBtn : m.copyEdit}
          </button>
        )}
        {sections.length > 0 && (
          <button
            type="button"
            className={`copy-topic-btn ${copied ? 'copied' : ''}`}
            onClick={onCopy}
            title={m.copyBtnTitle}
          >
            {copied ? m.copiedBtn : m.copyForAI}
          </button>
        )}
      </div>
    </article>
  );
};
