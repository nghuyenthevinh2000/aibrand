import { IonIcon } from '@ionic/react';
import { checkmarkOutline, shareSocialOutline } from 'ionicons/icons';
import React, { useEffect, useMemo, useRef, useState } from 'react';

import { ensureTempUserId } from '../../api';
import { auth } from '../../firebase';
import { useLocale } from '../../locales';
import {
  cleanTopicTitle,
  formatCompact,
  formatNumber,
  formatTime,
  getPlatformIcon,
  PLATFORM_LABELS,
  sortPlatformCounts,
  TERMINAL,
} from '../format';
import type { CreatorTopVideo, DiscoveredCreator, JobSummary, Sheet } from '../types';

import './KeywordHistoryMode.css';

type KeywordHistoryCardProps = {
  item: JobSummary;
  tourDemoId: string;
  onSelectJob: (id: string | null) => void;
  onDeleteJob: (id: string, e: React.MouseEvent) => void;
};

export const KeywordHistoryCard: React.FC<KeywordHistoryCardProps> = ({
  item,
  tourDemoId,
  onSelectJob,
  onDeleteJob,
}) => {
  const { t } = useLocale();
  const m = t.analyzer;
  const isRunning = !TERMINAL.has(item.status);
  const title = cleanTopicTitle(item.filename);

  return (
    <div
      className={`history-card mode-keyword ${isRunning ? 'running-card' : ''}`}
      onClick={() => onSelectJob(item.id)}
      role="button"
      tabIndex={0}
    >
      <div className="history-head">
        <span className="history-filename" title={title}>
          {title}
        </span>
        <div className="history-badges">
          <span className="badge kind-keyword">{m.kindLabel.keyword}</span>
          <span className={`badge ${item.status}`}>
            {isRunning && <span className="live-dot" />}
            {t.analysis.statusLabel[item.status] || item.status}
          </span>
        </div>
      </div>
      <div className="history-meta muted">
        <span>{formatTime(item.created_at)}</span>
        <span>·</span>
        <span>{m.topicsCount(item.total_sheets)}</span>
        {item.total_topics > 0 && (
          <>
            <span>·</span>
            <span className="history-topics">
              {item.total_topics} {m.videoUnit}
            </span>
          </>
        )}
        {isRunning && item.total_sheets > 0 && (
          <>
            <span>·</span>
            <span>{m.doneProgress(item.completed_sheets, item.total_sheets)}</span>
          </>
        )}
      </div>
      <div className="history-actions">
        <button
          type="button"
          className="ghost small history-view-btn"
          onClick={(e) => {
            e.stopPropagation();
            onSelectJob(item.id);
          }}
        >
          {isRunning ? m.viewProgress : m.viewResults}
        </button>
        {item.id !== tourDemoId && !item.id.startsWith('__tour_demo__') && (
          <button
            type="button"
            className="channel-del-btn"
            aria-label={m.deleteRunAria(title)}
            title={m.deleteRunTitle}
            onClick={(e) => onDeleteJob(item.id, e)}
          >
            ✕
          </button>
        )}
      </div>
    </div>
  );
};

type KeywordJobSheetProps = {
  jobId?: string;
  sheet: Sheet;
  index: number;
  blocked?: boolean;
  isAuthenticated?: boolean;
  onOpenAuth?: () => void;
  onAddCreator?: (creator: { name: string; url: string; platform?: string }) => void;
  onAnalyzeCreators?: (creators: { name: string; url: string; platform?: string }[], sheetName: string) => void;
};

const KIND_LABELS: Record<string, string> = {
  original: 'Original',
  abbreviation: 'Abbr',
  vi: 'VI',
};

function deriveYouTubeThumb(url?: string): string {
  if (!url) return '';
  const m = url.match(/(?:youtube\.com\/(?:watch\?v=|shorts\/)|youtu\.be\/)([A-Za-z0-9_-]{6,})/);
  return m ? `https://i.ytimg.com/vi/${m[1]}/hqdefault.jpg` : '';
}

function upgradeYouTubeThumb(url?: string): string {
  if (!url) return '';
  const m = url.match(/^(https?:\/\/i\.ytimg\.com\/vi\/[A-Za-z0-9_-]{6,}\/)(?:hqdefault|mqdefault|default|hq([123])|([123]))\.jpg(?:\?.*)?$/);
  if (!m) return url;
  const slot = m[2] || m[3];
  return `${m[1]}${slot ? `sd${slot}` : 'maxresdefault'}.jpg`;
}

function getCreatorTopSlots(creator: DiscoveredCreator, sheet: Sheet): CreatorTopVideo[] {
  const slots: CreatorTopVideo[] = [];
  for (const v of creator.top_videos ?? []) {
    if (slots.length >= 3) break;
    slots.push({
      title: v.title || '',
      url: v.url || '',
      thumbnail_url: v.thumbnail_url || deriveYouTubeThumb(v.url),
      views: v.views || 0,
    });
  }
  if (slots.length < 3 && creator.top_thumbnails?.length) {
    for (const thumb of creator.top_thumbnails) {
      if (slots.length >= 3) break;
      if (thumb && !slots.some((s) => s.thumbnail_url === thumb)) {
        slots.push({ thumbnail_url: thumb });
      }
    }
  }
  if (slots.length < 3 && sheet.topics?.length) {
    const cKey = (creator.url || '').toLowerCase();
    const cHandle = (creator.handle || '').toLowerCase();
    for (const topic of sheet.topics) {
      if (slots.length >= 3) break;
      const tUrl = (topic.author_url || '').toLowerCase();
      const tHandle = (topic.author_handle || '').toLowerCase();
      if ((cKey && tUrl === cKey) || (cHandle && tHandle === cHandle)) {
        const vidUrl = topic.reel_url || topic.source_urls?.[0] || '';
        if (!slots.some((s) => s.url && s.url === vidUrl)) {
          slots.push({
            title: topic.title || '',
            url: vidUrl,
            thumbnail_url: deriveYouTubeThumb(vidUrl),
            views: topic.views || 0,
          });
        }
      }
    }
  }
  while (slots.length < 3) {
    slots.push({});
  }
  return slots;
}

function creatorKey(c: DiscoveredCreator): string {
  return (c.url || `${c.platform}:${c.handle || c.name}`).toLowerCase();
}

type SwipeState = {
  decisions: Record<string, boolean>;
  order: string[];
};

function loadSwipeState(storageKey: string): SwipeState {
  try {
    const raw = localStorage.getItem(storageKey);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<SwipeState>;
      if (parsed && typeof parsed.decisions === 'object' && parsed.decisions && Array.isArray(parsed.order)) {
        return { decisions: parsed.decisions, order: parsed.order };
      }
    }
  } catch {
    // ignore storage errors
  }
  return { decisions: {}, order: [] };
}

function saveSwipeState(storageKey: string, state: SwipeState): void {
  try {
    localStorage.setItem(storageKey, JSON.stringify(state));
  } catch {
    // ignore storage errors
  }
}

const GUEST_CHANNEL_LIMIT = 30;

const CreatorSwipeDeck: React.FC<{
  creators: DiscoveredCreator[];
  totalCreators?: number;
  creatorsLimited?: boolean;
  sheet: Sheet;
  blocked: boolean;
  isRunning: boolean;
  isAuthenticated?: boolean;
  filteredPlatforms?: string[];
  onClearPlatformFilter?: () => void;
  onViewedChange?: (viewed: number) => void;
  onOpenAuth?: () => void;
  onAddCreator?: (creator: { name: string; url: string; platform?: string }) => void;
  onAnalyzeCreators?: (creators: { name: string; url: string; platform?: string }[], sheetName: string) => void;
}> = ({ creators, totalCreators, creatorsLimited = false, sheet, blocked, isRunning, isAuthenticated = false, filteredPlatforms, onClearPlatformFilter, onViewedChange, onOpenAuth, onAddCreator, onAnalyzeCreators }) => {
  const { t } = useLocale();
  const km = t.analysis.keywordResult;
  const storageKey = `aibrand_swipe_deck_${sheet.slug || sheet.name}`;

  const [swipeState, setSwipeState] = useState<SwipeState>(() => loadSwipeState(storageKey));
  const [dragOffset, setDragOffset] = useState(0);
  const [isDragging, setIsDragging] = useState(false);
  const [brokenThumbs, setBrokenThumbs] = useState<Record<string, boolean>>({});
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [galleryIndex, setGalleryIndex] = useState(0);
  const [galleryDragY, setGalleryDragY] = useState(0);
  const startXRef = useRef<number | null>(null);
  const startYRef = useRef<number | null>(null);
  const dragAxisRef = useRef<'x' | 'y' | null>(null);

  const deckCreators = creators;

  const unswipedCreators = useMemo(
    () => deckCreators.filter((c) => !(creatorKey(c) in swipeState.decisions)),
    [deckCreators, swipeState.decisions],
  );
  const currentIndex = deckCreators.length - unswipedCreators.length;
  const displayTotal = totalCreators && totalCreators > deckCreators.length ? totalCreators : deckCreators.length;
  const activeCreator = unswipedCreators[0];
  const nextCreator = unswipedCreators[1];

  useEffect(() => {
    const viewed = activeCreator ? Math.min(deckCreators.length, currentIndex + 1) : deckCreators.length;
    onViewedChange?.(viewed);
  }, [activeCreator, currentIndex, deckCreators.length, onViewedChange]);

  const likedCreators = useMemo(
    () => creators.filter((c) => swipeState.decisions[creatorKey(c)] === true),
    [creators, swipeState.decisions],
  );
  const likedWithUrl = useMemo(() => likedCreators.filter((c) => !!c.url), [likedCreators]);

  const activeSlots = useMemo(
    () => (activeCreator ? getCreatorTopSlots(activeCreator, sheet) : []),
    [activeCreator, sheet],
  );
  const nextSlots = useMemo(() => (nextCreator ? getCreatorTopSlots(nextCreator, sheet) : []), [nextCreator, sheet]);

  const updateSwipeState = (next: SwipeState) => {
    setSwipeState(next);
    saveSwipeState(storageKey, next);
  };

  const commitSwipe = (liked: boolean) => {
    if (!activeCreator) return;
    const key = creatorKey(activeCreator);
    setDragOffset(0);
    setIsDragging(false);
    startXRef.current = null;
    updateSwipeState({
      decisions: { ...swipeState.decisions, [key]: liked },
      order: [...swipeState.order.filter((k) => k !== key), key],
    });
    if (liked) {
      if (!auth.currentUser) {
        ensureTempUserId();
      }
      if (activeCreator.url) {
        onAddCreator?.({
          name: activeCreator.name || activeCreator.handle,
          url: activeCreator.url,
          platform: activeCreator.platform,
        });
      }
      setSavedNotice(km.swipeSavedToast(activeCreator.name || `@${activeCreator.handle}`));
    } else {
      setSavedNotice(null);
    }
  };

  const handleUndo = () => {
    if (swipeState.order.length === 0) return;
    const lastKey = swipeState.order[swipeState.order.length - 1];
    const nextDecisions = { ...swipeState.decisions };
    delete nextDecisions[lastKey];
    updateSwipeState({
      decisions: nextDecisions,
      order: swipeState.order.slice(0, -1),
    });
    setDragOffset(0);
    setSavedNotice(null);
  };

  const handleReset = () => {
    updateSwipeState({ decisions: {}, order: [] });
    setDragOffset(0);
    setSavedNotice(null);
  };

  const activeKey = activeCreator ? creatorKey(activeCreator) : '';
  useEffect(() => {
    setGalleryIndex(0);
    setGalleryDragY(0);
  }, [activeKey]);

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('a, button')) return;
    startXRef.current = e.clientX;
    startYRef.current = e.clientY;
    dragAxisRef.current = null;
    setIsDragging(true);
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // ignore if unsupported in jsdom
    }
  };

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (startXRef.current === null) return;
    const dx = e.clientX - startXRef.current;
    const dy = startYRef.current !== null ? e.clientY - startYRef.current : 0;
    if (!dragAxisRef.current && (Math.abs(dx) > 8 || Math.abs(dy) > 8)) {
      dragAxisRef.current = Math.abs(dy) > Math.abs(dx) ? 'y' : 'x';
    }
    if (dragAxisRef.current === 'y') {
      setGalleryDragY(dy);
    } else {
      setDragOffset(dx);
    }
  };

  const onPointerEnd = () => {
    if (startXRef.current === null) return;
    if (dragAxisRef.current === 'y') {
      if (galleryDragY <= -40 && galleryIndex < 2) {
        setGalleryIndex((i) => Math.min(2, i + 1));
      } else if (galleryDragY >= 40 && galleryIndex > 0) {
        setGalleryIndex((i) => Math.max(0, i - 1));
      }
      setGalleryDragY(0);
      setIsDragging(false);
      startXRef.current = null;
      startYRef.current = null;
      dragAxisRef.current = null;
    } else if (dragOffset >= 80) {
      commitSwipe(true);
    } else if (dragOffset <= -80) {
      commitSwipe(false);
    } else {
      setDragOffset(0);
      setIsDragging(false);
      startXRef.current = null;
      startYRef.current = null;
      dragAxisRef.current = null;
    }
  };

  const renderGallery = (creator: DiscoveredCreator, slots: CreatorTopVideo[], activeIdx = 0, dragY = 0) => (
    <div
      className="creator-swipe-gallery"
      onWheel={(e) => {
        if (Math.abs(e.deltaY) < 12) return;
        e.preventDefault();
        setGalleryIndex((i) => (e.deltaY > 0 ? Math.min(slots.length - 1, i + 1) : Math.max(0, i - 1)));
      }}
    >
      {slots.map((slot, idx) => {
        const thumbKey = `${creatorKey(creator)}:${idx}:${slot.thumbnail_url || ''}`;
        const upgraded = upgradeYouTubeThumb(slot.thumbnail_url);
        const useFallback = Boolean(brokenThumbs[`${thumbKey}:hd`]);
        const imgSrc = useFallback ? slot.thumbnail_url : upgraded;
        const showImg = Boolean(imgSrc && !brokenThumbs[thumbKey]);
        return (
          <div
            key={idx}
            className={`creator-swipe-thumb slot-${idx}`}
            style={{ transform: `translateY(calc(${(idx - activeIdx) * 100}% + ${dragY}px))` }}
          >
            {showImg ? (
              <img
                src={imgSrc}
                alt={slot.title || creator.name || `@${creator.handle}`}
                loading="lazy"
                draggable={false}
                onError={() => {
                  if (!useFallback && upgraded !== slot.thumbnail_url) {
                    setBrokenThumbs((prev) => ({ ...prev, [`${thumbKey}:hd`]: true }));
                  } else {
                    setBrokenThumbs((prev) => ({ ...prev, [thumbKey]: true }));
                  }
                }}
              />
            ) : (
              <div className="swipe-thumb-fallback">
                <IonIcon icon={getPlatformIcon(creator.platform || 'web')} aria-hidden="true" />
                <span className="swipe-thumb-title">{slot.title || km.swipeTopVideoFallback}</span>
              </div>
            )}
            {typeof slot.views === 'number' && slot.views > 0 && (
              <span className="swipe-thumb-views">{formatCompact(slot.views)}</span>
            )}
          </div>
        );
      })}
      {slots.length > 1 && (
        <div className="swipe-gallery-dots">
          {slots.map((_, idx) => (
            <button
              key={idx}
              type="button"
              aria-label={`Image ${idx + 1}`}
              className={`swipe-gallery-dot ${idx === activeIdx ? 'active' : ''}`}
              onClick={() => setGalleryIndex(idx)}
            />
          ))}
        </div>
      )}
    </div>
  );

  if (!activeCreator) {
    if (isRunning) {
      return (
        <div className="creator-swipe-done">
          <strong>{km.swipeStreamingHeading}</strong>
          <p className="muted">{km.swipeStreamingSummary(likedCreators.length, creators.length)}</p>
        </div>
      );
    }
    const hasMorePlatforms = Boolean(filteredPlatforms && filteredPlatforms.length > 0);
    return (
      <div className="creator-swipe-done">
        <strong>
          {creatorsLimited
            ? km.swipeLockedHeading(creators.length, displayTotal)
            : hasMorePlatforms
              ? km.swipeFilteredDoneHeading(filteredPlatforms!.join(', '))
              : km.swipeDoneHeading}
        </strong>
        <p className="muted">
          {km.swipeDoneSummary(likedCreators.length, creators.length)}
          {hasMorePlatforms && !creatorsLimited ? ` ${km.swipeFilteredDoneHint}` : ''}
        </p>
        {likedCreators.length > 0 && (
          <div className="creator-swipe-liked-pills">
            {likedCreators.map((c) => (
              <span key={creatorKey(c)} className="pool">
                ♥ {c.name || `@${c.handle}`}
              </span>
            ))}
          </div>
        )}
        {!isAuthenticated && (creatorsLimited || likedCreators.length > 0) && (
          <div className="alert warn creator-swipe-auth-prompt">
            <span>{creatorsLimited ? km.swipeLockedPrompt(displayTotal) : km.swipeAuthPrompt(likedCreators.length)}</span>
            {onOpenAuth && (
              <button type="button" className="primary small" onClick={onOpenAuth}>
                {creatorsLimited ? km.swipeLockedBtn : km.swipeAuthBtn}
              </button>
            )}
          </div>
        )}
        <div className="creator-swipe-done-actions">
          {hasMorePlatforms && onClearPlatformFilter && (
            <button type="button" className="ghost small" onClick={onClearPlatformFilter}>
              {km.swipeShowAllPlatformsBtn}
            </button>
          )}
          {isAuthenticated && onAnalyzeCreators && likedWithUrl.length > 0 && (
            <button
              type="button"
              className="topic-run-btn"
              disabled={blocked}
              onClick={() =>
                onAnalyzeCreators(
                  likedWithUrl.map((c) => ({
                    name: c.name || c.handle,
                    url: c.url,
                    platform: c.platform,
                  })),
                  sheet.name,
                )
              }
            >
              ▶ {km.swipeAnalyzeLikedBtn(likedWithUrl.length)}
            </button>
          )}
          <button type="button" className="ghost small" onClick={handleReset}>
            ↺ {km.swipeResetBtn}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="creator-swipe-shell">
      <div className="creator-swipe-stage">
        <span className="creator-swipe-counter">
          {currentIndex + 1} / {displayTotal}
          {isRunning && creators.length < displayTotal ? ` (${creators.length} ready)` : isRunning ? '+' : ''}
        </span>
        {nextCreator && (
          <div className="creator-swipe-card is-next" aria-hidden="true">
            {renderGallery(nextCreator, nextSlots)}
          </div>
        )}

        <div
          className={`creator-swipe-card ${isDragging ? 'is-dragging' : ''}`}
          style={{
            transform: dragOffset
              ? `translateX(${dragOffset}px) rotate(${(dragOffset * 0.04).toFixed(2)}deg)`
              : undefined,
          }}
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === 'ArrowRight') {
              e.preventDefault();
              commitSwipe(true);
            } else if (e.key === 'ArrowLeft') {
              e.preventDefault();
              commitSwipe(false);
            }
          }}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
        >
          {dragOffset > 24 && <span className="swipe-stamp like">{km.swipeLikeStamp}</span>}
          {dragOffset < -24 && <span className="swipe-stamp skip">{km.swipeSkipStamp}</span>}

          {renderGallery(activeCreator, activeSlots, galleryIndex, galleryDragY)}

          <div className="creator-swipe-info">
            <div className="creator-row-main">
              {activeCreator.url ? (
                <a href={activeCreator.url} target="_blank" rel="noreferrer" className="creator-link creator-name">
                  {activeCreator.name || `@${activeCreator.handle}`} ↗
                </a>
              ) : (
                <span className="creator-name">{activeCreator.name || `@${activeCreator.handle}`}</span>
              )}
              <span className="pool">{activeCreator.platform}</span>
              {activeCreator.relevance_score != null && (
                <span
                  className={`creator-rel-score ${
                    activeCreator.relevance_score >= 85
                      ? 'is-high'
                      : activeCreator.relevance_score >= 70
                        ? 'is-mid'
                        : 'is-low'
                  }`}
                >
                  <span className="creator-rel-label">{km.relevanceLabel}</span>
                  <span>{activeCreator.relevance_score}/100</span>
                </span>
              )}
            </div>
            <div className="creator-swipe-metrics muted">
              <span>
                {activeCreator.followers && activeCreator.followers > 0
                  ? km.followers(formatCompact(activeCreator.followers))
                  : '—'}
              </span>
              {activeCreator.top_views > 0 && (
                <>
                  <span>·</span>
                  <span>{t.analysis.viewsShort(formatCompact(activeCreator.top_views))}</span>
                </>
              )}
            </div>
          </div>
        </div>
      </div>

      <div className="creator-swipe-actions">
        <button
          type="button"
          className="swipe-action-btn skip"
          aria-label={km.swipeSkipBtn}
          title={km.swipeSkipBtn}
          onClick={() => commitSwipe(false)}
        >
          ✕
        </button>
        <button
          type="button"
          className="swipe-action-btn undo"
          aria-label={km.swipeUndoBtn}
          title={km.swipeUndoBtn}
          disabled={swipeState.order.length === 0}
          onClick={handleUndo}
        >
          ↺
        </button>
        <button
          type="button"
          className="swipe-action-btn like"
          aria-label={km.swipeLikeBtn}
          title={km.swipeLikeBtn}
          onClick={() => commitSwipe(true)}
        >
          ♥
        </button>
      </div>

      <p className="creator-swipe-hint muted">{savedNotice || km.swipeHint}</p>
    </div>
  );
};

export const KeywordJobSheet: React.FC<KeywordJobSheetProps> = ({
  jobId,
  sheet,
  index,
  blocked = false,
  isAuthenticated = Boolean(auth.currentUser),
  onOpenAuth,
  onAddCreator,
  onAnalyzeCreators,
}) => {
  const { t } = useLocale();
  const m = t.analysis;
  const km = m.keywordResult;
  const queries = sheet.queries ?? [];
  const creators = sheet.creators ?? [];
  const relevantCreators = creators.filter(
    (c) => (c.relevance || '').toLowerCase() !== 'off_topic' && (c.relevance_score == null || c.relevance_score > 50),
  );
  const visibleCreators = !isAuthenticated ? relevantCreators.slice(0, GUEST_CHANNEL_LIMIT) : relevantCreators;
  const creatorsLimited =
    !isAuthenticated &&
    Boolean(
      sheet.creators_limited ||
        relevantCreators.length > GUEST_CHANNEL_LIMIT ||
        (sheet.total_creators && sheet.total_creators > visibleCreators.length),
    );
  const counts: Record<string, number> = {};
  visibleCreators.forEach((c) => {
    const p = c.platform || 'facebook';
    counts[p] = (counts[p] || 0) + 1;
  });

  const [selectedPlatforms, setSelectedPlatforms] = useState<Set<string>>(() => new Set());
  const [dismissedError, setDismissedError] = useState<string | null>(null);
  const [viewedCount, setViewedCount] = useState(0);
  const [shareCopied, setShareCopied] = useState(false);

  const handleShare = () => {
    if (!jobId) return;
    const shareUrl = `${window.location.origin}/?tab=analyzer&job_id=${encodeURIComponent(jobId)}&share=1`;
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(shareUrl).catch(() => {});
    } else {
      const ta = document.createElement('textarea');
      ta.value = shareUrl;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand('copy');
      } finally {
        document.body.removeChild(ta);
      }
    }
    setShareCopied(true);
    window.setTimeout(() => setShareCopied(false), 2000);
  };

  useEffect(() => {
    setDismissedError(null);
  }, [sheet.slug, sheet.error]);

  const activeErrorPopup = sheet.error && sheet.error !== dismissedError ? sheet.error : null;

  const togglePlatform = (platform: string) => {
    setSelectedPlatforms((prev) => {
      const next = new Set(prev);
      if (next.has(platform)) next.delete(platform);
      else next.add(platform);
      return next;
    });
  };

  const filteredCreators =
    selectedPlatforms.size > 0
      ? visibleCreators.filter((c) => selectedPlatforms.has(c.platform || 'facebook'))
      : visibleCreators;

  const deckKey = `${sheet.slug}:${Array.from(selectedPlatforms).sort().join(',')}`;
  const isFiltered = selectedPlatforms.size > 0;
  const totalCreatorsCount =
    !isFiltered && (sheet.status === 'running' || creatorsLimited) && sheet.total_creators && sheet.total_creators > filteredCreators.length
      ? sheet.total_creators
      : filteredCreators.length;
  const shownViewed = filteredCreators.length > 0 ? Math.max(1, Math.min(viewedCount || 1, filteredCreators.length)) : 0;
  const hasUnselectedPlatforms =
    selectedPlatforms.size > 0 && Object.keys(counts).some((p) => !selectedPlatforms.has(p));
  const activeFilteredPlatformLabels = hasUnselectedPlatforms
    ? Array.from(selectedPlatforms).map((p) => PLATFORM_LABELS[p] || p)
    : undefined;

  return (
    <div className="sheet mode-keyword">
      <div className="sheet-head">
        <span className="sheet-index">{String(index + 1).padStart(2, '0')}</span>
        <span className="sheet-title">
          <strong>{sheet.name}</strong>
        </span>
        {jobId && (
          <button
            type="button"
            className="ghost small"
            aria-label={shareCopied ? 'Copied share link' : 'Share analysis'}
            title={shareCopied ? 'Copied share link' : 'Share analysis'}
            onClick={handleShare}
          >
            <IonIcon icon={shareCopied ? checkmarkOutline : shareSocialOutline} aria-hidden="true" />
          </button>
        )}
        <span className={`badge ${sheet.status}`}>{sheet.status}</span>
      </div>

      {sheet.notice && <div className="alert warn">{sheet.notice}</div>}
      {sheet.status === 'completed' && sheet.reels === 0 && !sheet.error && !sheet.notice && (
        <div className="alert warn">{m.keywordEmptyText}</div>
      )}
      {sheet.status === 'pending' && <p className="muted">{m.waitingTurn}</p>}
      {sheet.status === 'running' && <p className="muted">{m.keywordRunningText}</p>}

      <div className="keyword-meta">
        {Object.keys(counts).length > 0 && (
          <div className="source-breakdown muted">
            {sortPlatformCounts(counts).map(([p, c]) => {
              const active = selectedPlatforms.has(p);
              return (
                <button
                  key={p}
                  type="button"
                  className={`platform-filter-btn ${active ? 'active' : ''}`}
                  aria-pressed={active}
                  aria-label={`${p}: ${c}`}
                  title={`${PLATFORM_LABELS[p] || p}: ${c}`}
                  onClick={() => togglePlatform(p)}
                >
                  <IonIcon icon={getPlatformIcon(p)} aria-hidden="true" />
                  <span>{c}</span>
                </button>
              );
            })}
          </div>
        )}

        {filteredCreators.length > 0 && (
          <div className="sheet keyword-subpanel">
            <div className="keyword-subpanel-head">
              <span className="sheet-title">
                <strong>{km.creatorsHeading}</strong>
              </span>
            </div>

            <CreatorSwipeDeck
              key={deckKey}
              creators={filteredCreators}
              totalCreators={totalCreatorsCount}
              creatorsLimited={creatorsLimited}
              sheet={sheet}
              blocked={blocked}
              isRunning={sheet.status === 'running'}
              isAuthenticated={isAuthenticated}
              filteredPlatforms={activeFilteredPlatformLabels}
              onClearPlatformFilter={() => setSelectedPlatforms(new Set())}
              onViewedChange={setViewedCount}
              onOpenAuth={onOpenAuth}
              onAddCreator={onAddCreator}
              onAnalyzeCreators={onAnalyzeCreators}
            />
          </div>
        )}
      </div>

      {activeErrorPopup && (
        <div className="payment-backdrop" onClick={() => setDismissedError(activeErrorPopup)}>
          <div
            className="payment-sheet"
            role="alertdialog"
            aria-modal="true"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="payment-sheet-head">
              <div className="payment-sheet-title">
                <span className="payment-cart-icon">⚠️</span>
                <h3>{t.library.linkErrorTitle}</h3>
              </div>
              <button
                type="button"
                className="payment-close-btn"
                aria-label={t.common.close}
                onClick={() => setDismissedError(activeErrorPopup)}
              >
                ✕
              </button>
            </div>
            <p className="muted payment-subtext">{activeErrorPopup}</p>
            <div className="payment-sheet-buttons">
              <button type="button" className="primary" onClick={() => setDismissedError(activeErrorPopup)}>
                {t.common.close}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
