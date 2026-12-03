import React, { useState } from 'react';

import { useLocale } from '../../locales';
import { cleanTopicTitle, copyToClipboard, formatCompact, formatNumber, formatTime, TERMINAL } from '../format';
import type { JobSummary, Sheet } from '../types';

import './HashtagHistoryMode.css';

type HashtagHistoryCardProps = {
  item: JobSummary;
  tourDemoId: string;
  onSelectJob: (id: string | null) => void;
  onDeleteJob: (id: string, e: React.MouseEvent) => void;
};

export const HashtagHistoryCard: React.FC<HashtagHistoryCardProps> = ({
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
      className={`history-card mode-hashtag ${isRunning ? 'running-card' : ''}`}
      onClick={() => onSelectJob(item.id)}
      role="button"
      tabIndex={0}
    >
      <div className="history-head">
        <span className="history-filename" title={title}>
          {title}
        </span>
        <div className="history-badges">
          <span className="badge kind-hashtag">{m.kindLabel.hashtag}</span>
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

type HashtagJobSheetProps = {
  sheet: Sheet;
  index: number;
};

export const HashtagJobSheet: React.FC<HashtagJobSheetProps> = ({ sheet, index }) => {
  const { t } = useLocale();
  const m = t.analysis;
  const [copiedHashtags, setCopiedHashtags] = useState(false);

  return (
    <div className="sheet mode-hashtag">
      <div className="sheet-head">
        <span className="sheet-index">{String(index + 1).padStart(2, '0')}</span>
        <span className="sheet-title">
          <strong>{sheet.name}</strong>
          <small className="muted">
            {m.hashtagSummaryMeta(sheet.queries?.length || 0, formatNumber(sheet.hashtags?.length ?? sheet.reels))}
          </small>
        </span>
        <span className={`badge ${sheet.status}`}>{sheet.status}</span>
      </div>

      {sheet.error && <div className="alert error">{sheet.error}</div>}
      {sheet.notice && <div className="alert warn">{sheet.notice}</div>}
      {sheet.status === 'completed' && sheet.reels === 0 && !sheet.error && !sheet.notice && (
        <div className="alert warn">{m.hashtagEmptyText}</div>
      )}
      {sheet.status === 'pending' && <p className="muted">{m.waitingTurn}</p>}
      {sheet.status === 'running' && <p className="muted">{m.hashtagRunningText}</p>}

      {(sheet.hashtags?.length ?? 0) > 0 && (
        <div className="sheet hashtag-subpanel">
          <div className="hashtag-subpanel-head">
            <span className="sheet-title">
              <strong>{m.hashtagResult.heading}</strong>
              <small className="muted">{sheet.hashtags!.length}</small>
            </span>
            {(sheet.hashtag_list?.length ?? 0) > 0 && (
              <button
                type="button"
                className="ghost small"
                onClick={() => {
                  void copyToClipboard(sheet.hashtag_list!.join(' '))
                    .then(() => {
                      setCopiedHashtags(true);
                      window.setTimeout(() => setCopiedHashtags(false), 1600);
                    })
                    .catch(() => {});
                }}
              >
                {copiedHashtags ? m.hashtagResult.copiedBtn : m.hashtagResult.copyAllBtn}
              </button>
            )}
          </div>
          <div className="hashtag-list">
            {sheet.hashtags!.map((item) => {
              const tv = Number(item.tiktok_views || 0);
              const ip = Number(item.instagram_posts || 0);
              const metric =
                tv > 0 && ip > 0
                  ? `${formatCompact(tv)} (+${formatCompact(ip)} IG)`
                  : tv > 0
                    ? formatCompact(tv)
                    : ip > 0
                      ? `${formatCompact(ip)} IG`
                      : '0';
              return (
                <div key={item.hashtag} className="hashtag-row">
                  <span className="hashtag-name">{item.hashtag}</span>
                  <span className="muted">{metric}</span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};
