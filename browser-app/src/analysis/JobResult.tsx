import React, { useEffect, useMemo, useRef, useState } from 'react';

import { useLocale } from '../locales';

import './analysis.css';
import { formatTime, TERMINAL } from './format';
import { HashtagJobSheet } from './modes/HashtagHistoryMode';
import { KeywordJobSheet } from './modes/KeywordHistoryMode';
import { ProfileJobSheet } from './modes/ProfileHistoryMode';
import { ReelJobSheet } from './modes/ReelHistoryMode';
import type { Job, JobKind, Sheet, Topic } from './types';

type JobResultProps = {
  job: Job;
  copiedKey: string | null;
  copiedEditKey?: string | null;
  blocked?: boolean;
  onCopyTopic: (topic: Topic, sheetName: string, key: string) => void;
  onCopyEdit?: (topic: Topic, sheetName: string, key: string) => void;
  onAddCreator?: (creator: { name: string; url: string; platform?: string }) => void;
  isAuthenticated?: boolean;
  onOpenAuth?: () => void;
  onAnalyzeCreators?: (creators: { name: string; url: string; platform?: string }[], sheetName: string) => void;
  onAnalyzeVideo?: (topic: Topic) => void;
};

type RunningStage = 'collect' | 'transcript' | 'research';
type StageRange = [number, number];

const STAGE_RANGES: Record<JobKind, Partial<Record<RunningStage, StageRange>>> = {
  profile: { collect: [0.05, 0.7], research: [0.7, 0.95] },
  keyword: { collect: [0.05, 0.25], research: [0.25, 0.95] },
  hashtag: { collect: [0.05, 0.7], research: [0.7, 0.95] },
  reel: { collect: [0.05, 0.2], transcript: [0.2, 0.55], research: [0.55, 0.95] },
};

const RESEARCH_STAGE_RE =
  /\bACP\b|harness|Phân tích hình ảnh|Đã phân tích hình ảnh|Đã trích xuất transcript|Không tìm thấy transcript|Hoàn tất:\s*\d+\s*reel/i;
const TRANSCRIPT_STAGE_RE = /transcript|phụ đề|Đang xử lý|Tải video để phân tích|Đang phân tích Reel/i;

function getSheetLogs(sheet: Sheet, job: Job) {
  return job.logs.filter(
    (l) => l.sheet === sheet.name || l.sheet === sheet.slug || (job.sheets.length === 1 && l.sheet !== null),
  );
}

function detectSheetStage(sheet: Sheet, sheetLogs: { message: string }[], kind: JobKind): RunningStage {
  if (
    sheet.reels > 0 ||
    (sheet.topics && sheet.topics.length > 0) ||
    (sheet.creators && sheet.creators.length > 0) ||
    sheetLogs.some((l) => RESEARCH_STAGE_RE.test(l.message))
  ) {
    return 'research';
  }
  if (STAGE_RANGES[kind].transcript && sheetLogs.some((l) => TRANSCRIPT_STAGE_RE.test(l.message))) {
    return 'transcript';
  }
  return 'collect';
}

function lastRatioSignal(logs: { message: string }[], ignoreRe?: RegExp): number {
  for (let i = logs.length - 1; i >= 0; i -= 1) {
    if (ignoreRe && ignoreRe.test(logs[i].message)) continue;
    const m = logs[i].message.match(/(\d+)\s*\/\s*(\d+)/);
    if (m) {
      const idx = Number(m[1]);
      const total = Number(m[2]);
      if (total > 0) return Math.min(1, idx / total);
    }
  }
  return 0;
}

function estimateRunningSheetFraction(
  sheet: Sheet,
  job: Job,
  stage: RunningStage,
  sheetLogs: { message: string }[],
  ticksInStage: number,
): number {
  const kind: JobKind = job.job_kind ?? 'profile';
  const [start, end] = STAGE_RANGES[kind][stage] ?? [0.05, 0.95];
  const logCount = sheetLogs.length || job.logs.length;

  let signal = 0;
  let tau = 30;
  if (stage === 'collect') {
    const ratio = lastRatioSignal(sheetLogs, /Bắt đầu sheet/i);
    signal = Math.max(0.65 * (1 - Math.exp(-logCount / 6)), 0.85 * ratio);
    if (sheet.queries && sheet.queries.length > 0) {
      signal = Math.max(signal, 0.6);
    }
    tau = end - start > 0.3 ? 35 : 18;
  } else if (stage === 'transcript') {
    const trLogs = sheetLogs.filter((l) => TRANSCRIPT_STAGE_RE.test(l.message));
    const ratio = lastRatioSignal(trLogs);
    signal = Math.max(0.65 * (1 - Math.exp(-trLogs.length / 4)), 0.75 * ratio);
  } else {
    const researchLogs = sheetLogs.filter((l) =>
      /\bACP\b|harness|Phân tích hình ảnh|Đã phân tích hình ảnh|Agent đã trả về/i.test(l.message),
    );
    if (kind === 'keyword') {
      const analyzedRatio =
        sheet.total_creators && sheet.total_creators > 0
          ? Math.min(1, (sheet.creators?.length ?? 0) / sheet.total_creators)
          : 0;
      signal = Math.max(0.25 * (1 - Math.exp(-researchLogs.length / 4)), analyzedRatio * 0.92);
      tau = 120;
    } else {
      signal = 0.55 * (1 - Math.exp(-researchLogs.length / 3));
      if ((sheet.topics && sheet.topics.length > 0) || (sheet.creators && sheet.creators.length > 0)) {
        signal = Math.max(signal, 0.82);
      }
      tau = 35;
    }
  }

  const withinStage = Math.min(1, signal + (1 - signal) * (1 - Math.exp(-ticksInStage / tau)));
  return Math.min(end, start + (end - start) * withinStage);
}

export const JobResult: React.FC<JobResultProps> = ({
  job,
  copiedKey,
  copiedEditKey,
  blocked = false,
  onCopyTopic,
  onCopyEdit,
  onAddCreator,
  isAuthenticated,
  onOpenAuth,
  onAnalyzeCreators,
  onAnalyzeVideo,
}) => {
  const { t } = useLocale();
  const m = t.analysis;
  const [showLogs, setShowLogs] = useState(false);
  const isRunning = !TERMINAL.has(job.status);
  const [tick, setTick] = useState(0);
  const maxPctRef = useRef<{ id: string; pct: number }>({ id: job.id, pct: 0 });
  const stageStartRef = useRef<{ key: string; tick: number }>({ key: '', tick: 0 });
  const kind: JobKind = job.job_kind ?? 'profile';

  useEffect(() => {
    setTick(0);
    stageStartRef.current = { key: '', tick: 0 };
    if (!isRunning) return;
    const timer = window.setInterval(() => setTick((prev) => prev + 1), 1000);
    return () => window.clearInterval(timer);
  }, [job.id, isRunning]);

  const progress = useMemo(() => {
    const total = job.sheets.length;
    const done = job.sheets.filter((sheet) => TERMINAL.has(sheet.status)).length;
    if (!total) return { done: 0, total: 0, pct: 0 };
    if (!isRunning) {
      return { done, total, pct: Math.round((done / total) * 100) };
    }

    let hasActiveSheet = false;
    const earned = job.sheets.reduce((acc, sheet) => {
      if (TERMINAL.has(sheet.status)) {
        hasActiveSheet = true;
        return acc + 1;
      }
      if (sheet.status === 'running' || job.current_sheet === sheet.name) {
        hasActiveSheet = true;
        const sheetLogs = getSheetLogs(sheet, job);
        const stage = detectSheetStage(sheet, sheetLogs, job.job_kind ?? 'profile');
        const stageKey = `${job.id}:${sheet.slug}:${stage}`;
        if (stageStartRef.current.key !== stageKey) {
          stageStartRef.current = { key: stageKey, tick };
        }
        const ticksInStage = Math.max(0, tick - stageStartRef.current.tick);
        return acc + estimateRunningSheetFraction(sheet, job, stage, sheetLogs, ticksInStage);
      }
      return acc;
    }, 0);

    const effectiveEarned = hasActiveSheet ? earned : Math.min(0.1, 0.04 + tick * 0.01) * total;
    const rawPct = Math.min(95, Math.max(4, Math.round((effectiveEarned / total) * 100)));

    if (maxPctRef.current.id !== job.id) {
      maxPctRef.current = { id: job.id, pct: rawPct };
    } else if (rawPct > maxPctRef.current.pct) {
      maxPctRef.current.pct = rawPct;
    }

    return { done, total, pct: maxPctRef.current.pct };
  }, [job, isRunning, tick]);

  const renderSheet = (sheet: Sheet, index: number) => {
    switch (kind) {
      case 'keyword':
        return (
          <KeywordJobSheet
            key={sheet.slug}
            jobId={job.id}
            sheet={sheet}
            index={index}
            blocked={blocked}
            onAddCreator={onAddCreator}
            isAuthenticated={isAuthenticated}
            onOpenAuth={onOpenAuth}
            onAnalyzeCreators={onAnalyzeCreators}
          />
        );
      case 'reel':
        return (
          <ReelJobSheet
            key={sheet.slug}
            sheet={sheet}
            index={index}
            copiedKey={copiedKey}
            copiedEditKey={copiedEditKey}
            onCopyTopic={onCopyTopic}
            onCopyEdit={onCopyEdit}
          />
        );
      case 'hashtag':
        return <HashtagJobSheet key={sheet.slug} sheet={sheet} index={index} />;
      case 'profile':
      default:
        return (
          <ProfileJobSheet
            key={sheet.slug}
            sheet={sheet}
            index={index}
            blocked={blocked}
            copiedEditKey={copiedEditKey}
            onCopyEdit={onCopyEdit}
            onAnalyzeVideo={onAnalyzeVideo}
          />
        );
    }
  };

  return (
    <>
      <div className="panel-head">
        <div>
          <h2>{m.resultsHeading}</h2>
          {job.created_at && <p className="muted count">{formatTime(job.created_at)}</p>}
        </div>
      </div>

      <div
        className={`bar ${isRunning ? 'running' : ''}`}
        role="progressbar"
        aria-valuenow={progress.pct}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <span style={{ width: `${progress.pct}%` }} />
      </div>
      <div className="progress-meta muted">
        <span>{progress.pct}%</span>
        <span>{job.current_sheet ? m.processingSheet(job.current_sheet) : ''}</span>
      </div>

      {job.sheets.map((sheet, index) => renderSheet(sheet, index))}

      <button className="ghost logs-toggle" type="button" onClick={() => setShowLogs((v) => !v)}>
        {showLogs ? m.hideLogs : m.showLogs(job.logs.length)}
      </button>
      {showLogs && (
        <pre className="logs">
          {job.logs
            .slice(-120)
            .map((e) => `${e.at.slice(11, 19)} ${e.sheet ? `[${e.sheet}] ` : ''}${e.message}`)
            .join('\n')}
        </pre>
      )}
    </>
  );
};
