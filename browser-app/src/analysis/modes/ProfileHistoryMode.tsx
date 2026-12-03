import { IonIcon } from '@ionic/react';
import React, { useMemo, useState } from 'react';

import { useLocale } from '../../locales';
import { ReelPlayerBox } from '../ReelPlayerBox';
import {
  cleanTopicTitle,
  formatCompact,
  formatNumber,
  formatTime,
  getEmbedUrl,
  getPlatformIcon,
  getTopicReelUrl,
  inferPlatform,
  PLATFORM_LABELS,
  sortPlatformCounts,
  TERMINAL,
} from '../format';
import type { JobSummary, Sheet, Topic } from '../types';

import './ProfileHistoryMode.css';

type ProfileHistoryCardProps = {
  item: JobSummary;
  tourDemoId: string;
  onSelectJob: (id: string | null) => void;
  onDeleteJob: (id: string, e: React.MouseEvent) => void;
};

export const ProfileHistoryCard: React.FC<ProfileHistoryCardProps> = ({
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
      className={`history-card mode-profile ${isRunning ? 'running-card' : ''}`}
      onClick={() => onSelectJob(item.id)}
      role="button"
      tabIndex={0}
    >
      <div className="history-head">
        <span className="history-filename" title={title}>
          {title}
        </span>
        <div className="history-badges">
          <span className="badge kind-profile">{m.kindLabel.profile}</span>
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
              {item.total_topics} {m.ideaUnit}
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

const ProfileVideoCard: React.FC<{
  topic: Topic;
  index: number;
  copiedEdit?: boolean;
  blocked?: boolean;
  onCopyEdit?: () => void;
  onAnalyzeVideo?: () => void;
}> = ({ topic, index, copiedEdit = false, blocked = false, onCopyEdit, onAnalyzeVideo }) => {
  const { t } = useLocale();
  const m = t.analysis;
  const reelUrl = getTopicReelUrl(topic);
  const platform = inferPlatform(topic, reelUrl);
  const platformLabel = PLATFORM_LABELS[platform] || 'Facebook';
  const embedUrl = getEmbedUrl(reelUrl, platform);

  return (
    <article className="topic reel-card profile-video-card">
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
            Phân Tích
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
      </div>
    </article>
  );
};

type ProfileJobSheetProps = {
  sheet: Sheet;
  index: number;
  blocked?: boolean;
  copiedEditKey?: string | null;
  onCopyEdit?: (topic: Topic, sheetName: string, key: string) => void;
  onAnalyzeVideo?: (topic: Topic) => void;
};

export const ProfileJobSheet: React.FC<ProfileJobSheetProps> = ({
  sheet,
  index,
  blocked = false,
  copiedEditKey,
  onCopyEdit,
  onAnalyzeVideo,
}) => {
  const { t } = useLocale();
  const m = t.analysis;
  const orderedTopics = useMemo(
    () => [...sheet.topics].sort((a, b) => (b.views || 0) - (a.views || 0)),
    [sheet.topics],
  );
  const [selectedPlatforms, setSelectedPlatforms] = useState<Set<string>>(() => new Set());
  const togglePlatform = (platform: string) => {
    setSelectedPlatforms((prev) => {
      const next = new Set(prev);
      if (next.has(platform)) next.delete(platform);
      else next.add(platform);
      return next;
    });
  };
  const platformCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    orderedTopics.forEach((topic) => {
      const p = topic.platform || inferPlatform(topic, getTopicReelUrl(topic)) || 'facebook';
      counts[p] = (counts[p] || 0) + 1;
    });
    return counts;
  }, [orderedTopics]);
  const visibleTopics = useMemo(() => {
    if (selectedPlatforms.size === 0) return orderedTopics;
    return orderedTopics.filter((topic) => {
      const p = topic.platform || inferPlatform(topic, getTopicReelUrl(topic)) || 'facebook';
      return selectedPlatforms.has(p);
    });
  }, [orderedTopics, selectedPlatforms]);

  return (
    <div className="sheet mode-profile">
      <div className="sheet-head">
        <span className="sheet-index">{String(index + 1).padStart(2, '0')}</span>
        <span className="sheet-title">
          <strong>{sheet.name}</strong>
          <small className="muted">{m.profileSummaryMeta(sheet.targets, formatNumber(sheet.reels))}</small>
        </span>
        <span className={`badge ${sheet.status}`}>{sheet.status}</span>
      </div>

      {sheet.error && <div className="alert error">{sheet.error}</div>}
      {sheet.notice && <div className="alert warn">{sheet.notice}</div>}
      {sheet.status === 'completed' && sheet.reels === 0 && !sheet.error && !sheet.notice && (
        <div className="alert warn">{m.profileEmptyText}</div>
      )}
      {sheet.status === 'pending' && <p className="muted">{m.waitingTurn}</p>}
      {sheet.status === 'running' && <p className="muted">{m.profileRunningText}</p>}

      {orderedTopics.length > 0 && (
        <>
          {Object.keys(platformCounts).length > 0 && (
            <div className="source-breakdown muted">
              {sortPlatformCounts(platformCounts).map(([p, c]) => {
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
          <div className="topics topics-carousel">
            {visibleTopics.map((topic, topicIndex) => {
              const key = `${sheet.slug}-${topicIndex}`;
              return (
                <ProfileVideoCard
                  key={topicIndex}
                  topic={topic}
                  index={topicIndex}
                  copiedEdit={copiedEditKey === key}
                  blocked={blocked}
                  onCopyEdit={onCopyEdit ? () => onCopyEdit(topic, sheet.name, key) : undefined}
                  onAnalyzeVideo={onAnalyzeVideo ? () => onAnalyzeVideo(topic) : undefined}
                />
              );
            })}
          </div>
        </>
      )}
    </div>
  );
};
