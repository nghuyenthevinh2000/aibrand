import React, { useState } from 'react';

import { JobResult } from '../analysis/JobResult';
import { HashtagHistoryCard } from '../analysis/modes/HashtagHistoryMode';
import { KeywordHistoryCard } from '../analysis/modes/KeywordHistoryMode';
import { ProfileHistoryCard } from '../analysis/modes/ProfileHistoryMode';
import { ReelHistoryCard } from '../analysis/modes/ReelHistoryMode';
import type { Job, JobKind, JobSummary, Topic } from '../analysis/types';
import { useLocale } from '../locales';

import { BrandAssistant, type AnalyzerViewMode } from './BrandAssistant';

type AnalyzerTabProps = {
  blocked: boolean;
  error: string | null;
  starting: boolean;
  jobId: string | null;
  job: Job | null;
  visibleHistory: JobSummary[];
  onSelectJob: (id: string | null) => void;
  onDeleteJob: (id: string, e: React.MouseEvent) => void;
  tourDemoId: string;
  copiedKey: string | null;
  copiedEditKey?: string | null;
  onCopyTopic: (topic: Topic, sheetName: string, key: string) => void;
  onCopyEdit?: (topic: Topic, sheetName: string, key: string) => void;
  onAddCreator: (creator: { name: string; url: string; platform?: string }) => void;
  onRunBrandAnalysis?: (focus: string, keywords: string[]) => void;
  onAnalyzeCreators?: (creators: { name: string; url: string; platform?: string }[], sheetName: string) => void;
  onAnalyzeVideo?: (topic: Topic) => void;
  onGoToLibrary: () => void;
  forceView?: 'scout' | 'history' | null;
};

type ResultsSectionProps = {
  id: string;
  title: string;
  items: JobSummary[];
  activeJob: Job | null;
  blocked: boolean;
  emptyText: string;
  emptyActionLabel?: string;
  onEmptyAction?: () => void;
  onSelectJob: (id: string | null) => void;
  onDeleteJob: (id: string, e: React.MouseEvent) => void;
  tourDemoId: string;
  copiedKey: string | null;
  copiedEditKey?: string | null;
  onCopyTopic: (topic: Topic, sheetName: string, key: string) => void;
  onCopyEdit?: (topic: Topic, sheetName: string, key: string) => void;
  onAddCreator: (creator: { name: string; url: string; platform?: string }) => void;
  onRunBrandAnalysis?: (focus: string, keywords: string[]) => void;
  onAnalyzeCreators?: (creators: { name: string; url: string; platform?: string }[], sheetName: string) => void;
  onAnalyzeVideo?: (topic: Topic) => void;
  highlighted?: boolean;
};

const JOB_KINDS: JobKind[] = ['keyword', 'profile', 'reel', 'hashtag'];

const ResultsSection: React.FC<ResultsSectionProps> = ({
  id,
  title,
  items,
  activeJob,
  blocked,
  emptyText,
  emptyActionLabel,
  onEmptyAction,
  onSelectJob,
  onDeleteJob,
  tourDemoId,
  copiedKey,
  copiedEditKey,
  onCopyTopic,
  onCopyEdit,
  onAddCreator,
  onAnalyzeCreators,
  onAnalyzeVideo,
  highlighted = false,
}) => {
  const { t } = useLocale();
  const m = t.analyzer;
  const [filterKind, setFilterKind] = useState<'all' | JobKind>('all');
  const filteredItems =
    filterKind === 'all' ? items : items.filter((item) => (item.job_kind ?? 'profile') === filterKind);

  return (
    <section className={`panel results-section ${highlighted ? 'results-highlight' : ''}`} id={id}>
      {!activeJob ? (
        items.length === 0 ? (
          <div className="empty">
            <p className="muted">{emptyText}</p>
            {emptyActionLabel && onEmptyAction && (
              <button type="button" className="ghost" onClick={onEmptyAction}>
                {emptyActionLabel}
              </button>
            )}
          </div>
        ) : (
          <>
            <div className="source-breakdown" role="group" aria-label={title}>
              {JOB_KINDS.map((kind) => {
                const count = items.filter((item) => (item.job_kind ?? 'profile') === kind).length;
                const active = filterKind === kind;
                return (
                  <button
                    key={kind}
                    type="button"
                    className={`platform-filter-btn ${active ? 'active' : ''}`}
                    aria-pressed={active}
                    onClick={() => setFilterKind(active ? 'all' : kind)}
                  >
                    {m.kindLabel[kind]} ({count})
                  </button>
                );
              })}
            </div>
            {filteredItems.length === 0 ? (
              <p className="muted empty">{m.historyFilteredEmpty}</p>
            ) : (
              <div className="history-list">
                {filteredItems.map((item) => {
                  const kind: JobKind = item.job_kind ?? 'profile';
                  switch (kind) {
                    case 'keyword':
                      return (
                        <KeywordHistoryCard
                          key={item.id}
                          item={item}
                          tourDemoId={tourDemoId}
                          onSelectJob={onSelectJob}
                          onDeleteJob={onDeleteJob}
                        />
                      );
                    case 'reel':
                      return (
                        <ReelHistoryCard
                          key={item.id}
                          item={item}
                          tourDemoId={tourDemoId}
                          onSelectJob={onSelectJob}
                          onDeleteJob={onDeleteJob}
                        />
                      );
                    case 'hashtag':
                      return (
                        <HashtagHistoryCard
                          key={item.id}
                          item={item}
                          tourDemoId={tourDemoId}
                          onSelectJob={onSelectJob}
                          onDeleteJob={onDeleteJob}
                        />
                      );
                    case 'profile':
                    default:
                      return (
                        <ProfileHistoryCard
                          key={item.id}
                          item={item}
                          tourDemoId={tourDemoId}
                          onSelectJob={onSelectJob}
                          onDeleteJob={onDeleteJob}
                        />
                      );
                  }
                })}
              </div>
            )}
          </>
        )
      ) : (
        <JobResult
          job={activeJob}
          historyCount={items.length}
          copiedKey={copiedKey}
          copiedEditKey={copiedEditKey}
          blocked={blocked}
          onBack={() => onSelectJob(null)}
          onCopyTopic={onCopyTopic}
          onCopyEdit={onCopyEdit}
          onAddCreator={onAddCreator}
          onAnalyzeCreators={onAnalyzeCreators}
          onAnalyzeVideo={onAnalyzeVideo}
        />
      )}
    </section>
  );
};

export const AnalyzerTab: React.FC<AnalyzerTabProps> = ({
  blocked,
  error,
  starting,
  jobId,
  job,
  visibleHistory,
  onSelectJob,
  onDeleteJob,
  tourDemoId,
  copiedKey,
  copiedEditKey,
  onCopyTopic,
  onCopyEdit,
  onAddCreator,
  onRunBrandAnalysis,
  onAnalyzeCreators,
  onAnalyzeVideo,
  onGoToLibrary,
  forceView = null,
}) => {
  const { t } = useLocale();
  const m = t.analyzer;
  const [activeView, setActiveView] = useState<AnalyzerViewMode>(() => (jobId || starting ? 'history' : 'scout'));
  const isKeywordJob = (job?.job_kind ?? 'profile') === 'keyword';
  const effectiveView: AnalyzerViewMode =
    forceView === 'scout'
      ? 'scout'
      : forceView === 'history'
        ? 'history'
        : activeView === 'scout' && (starting || !jobId || !job || isKeywordJob)
          ? 'scout'
          : starting || Boolean(jobId)
            ? 'history'
            : activeView;
  const showResults =
    effectiveView === 'history' ||
    (effectiveView === 'scout' && (starting || Boolean(jobId && (!job || isKeywordJob))));

  return (
    <>
      <BrandAssistant
        activeView={effectiveView}
        showHistory={effectiveView === 'history'}
        blocked={blocked}
        onSelectScout={() => {
          setActiveView('scout');
          if (jobId && job?.job_kind !== 'keyword') onSelectJob(null);
        }}
        onSelectHistory={() => setActiveView('history')}
        onRunBrandAnalysis={onRunBrandAnalysis}
      />

      {showResults && (
        <div id="results" style={{ display: 'contents' }}>
          {error && <div className="alert error">{error}</div>}
          {starting ? (
            <section className="panel">
              <div className="empty">
                <p className="muted">{m.creatingJob}</p>
              </div>
            </section>
          ) : jobId && !job ? (
            <section className="panel">
              <div className="empty">
                <p className="muted">{m.loadingResults}</p>
              </div>
            </section>
          ) : (
            <>
              <ResultsSection
                id="results-analysis"
                title={m.brandAssistant.historyTab}
                items={visibleHistory}
                activeJob={job}
                blocked={blocked}
                emptyText={m.historyEmpty}
                emptyActionLabel={m.goToLibraryBtn}
                onEmptyAction={onGoToLibrary}
                onSelectJob={onSelectJob}
                onDeleteJob={onDeleteJob}
                tourDemoId={tourDemoId}
                copiedKey={copiedKey}
                copiedEditKey={copiedEditKey}
                onCopyTopic={onCopyTopic}
                onCopyEdit={onCopyEdit}
                onAddCreator={onAddCreator}
                onAnalyzeCreators={onAnalyzeCreators}
                onAnalyzeVideo={onAnalyzeVideo}
              />
            </>
          )}
        </div>
      )}
    </>
  );
};
