import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

import { estimateSpeakingSeconds, splitTeleprompterLines } from './analysis/modes/ReelHistoryMode';
import type { Job } from './analysis/types';
import { AnalyzerTab } from './components/AnalyzerTab';
import { BrandPanel } from './components/BrandPanel';
import * as firebaseMod from './firebase';
import Home from './pages/Home';

const profileJobFixture = {
  id: 'job_profile_1',
  status: 'completed',
  filename: 'all_topics.json',
  created_at: '2026-11-12T10:00:00Z',
  current_sheet: null,
  sheets: [
    {
      name: 'Ẩm thực',
      slug: 'am-thuc',
      status: 'completed',
      targets: 2,
      reels: 5,
      pool_distribution: { pool_1: 3, pool_2: 2 },
      source_breakdown: { glasser_api: ['chan1'], cache: ['chan2'], empty: [] },
      error: null,
      notice: null,
      topics: [
        {
          title: 'Low views topic',
          hook: 'Hook low',
          angle: 'Angle low',
          why_viral: 'Why low',
          outline: ['Step 1'],
          format: 'talking_head',
          source_urls: ['https://www.facebook.com/reel/111'],
          generated_by: 'agent',
          views: 1000,
          velocity_per_hour: 100,
          author_handle: 'chef_a',
          transcript: 'Transcript low',
        },
        {
          title: 'High views topic',
          hook: 'Hook high',
          angle: 'Angle high',
          why_viral: 'Why high',
          outline: ['Step 1', 'Step 2'],
          format: 'talking_head',
          source_urls: ['https://www.facebook.com/reel/222'],
          generated_by: 'agent',
          views: 50000,
          velocity_per_hour: 2500,
          author_handle: 'chef_b',
          transcript: 'Transcript high',
        },
      ],
    },
  ],
  logs: [{ at: '2026-11-12T10:00:05Z', sheet: 'am-thuc', message: 'Done' }],
};

const savedReelJobFixture = {
  id: 'job_reel_1',
  job_kind: 'reel',
  status: 'completed',
  filename: 'Reel đã lưu',
  created_at: '2026-11-12T11:00:00Z',
  current_sheet: null,
  sheets: [
    {
      name: 'Reel đã lưu',
      slug: 'saved-reel-1',
      status: 'completed',
      targets: 2,
      reels: 2,
      pool_distribution: { pool_1: 1 },
      source_breakdown: { glasser_api: ['reel_1'] },
      error: null,
      notice: null,
      topics: [
        {
          title: 'First saved reel',
          hook: 'Reel hook 1',
          angle: 'Reel angle 1',
          why_viral: 'Reel why viral 1',
          outline: ['Open', 'Close'],
          format: 'single_reel',
          source_urls: ['https://www.facebook.com/reel/333'],
          generated_by: 'agent',
          views: 500,
          author_handle: 'creator_1',
          transcript: 'Reel transcript 1',
          visual: 'Close-up cooking shots',
        },
        {
          title: 'Second saved reel',
          hook: 'Reel hook 2',
          angle: 'Reel angle 2',
          why_viral: 'Reel why viral 2',
          outline: ['Intro'],
          format: 'single_reel',
          source_urls: ['https://www.facebook.com/reel/444'],
          generated_by: 'agent',
          views: 9000,
          author_handle: 'creator_2',
          transcript: 'Reel transcript 2',
        },
      ],
    },
  ],
  logs: [{ at: '2026-11-12T11:00:05Z', sheet: 'saved-reel-1', message: 'Reel done' }],
};

function setupMockFetch(jobsById: Record<string, unknown>) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
    const parsed = new URL(url, 'http://localhost');
    const path = parsed.pathname;
    if (path === '/api/jobs' && init?.method === 'POST') {
      const kind = parsed.searchParams.get('job_kind') || 'profile';
      const created = {
        id: `job_${kind}_new`,
        job_kind: kind,
        status: 'running',
        filename: 'new.json',
        created_at: '2026-11-12T12:00:00Z',
        current_sheet: '48h Viral Reel',
        sheets: [
          {
            name: '48h Viral Reel',
            slug: 'reel-555',
            status: 'running',
            targets: 1,
            reels: 0,
            pool_distribution: {},
            topics: [],
            error: null,
          },
        ],
        logs: [],
      };
      jobsById[created.id] = created;
      return new Response(JSON.stringify(created), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (path.startsWith('/api/jobs/')) {
      const id = path.replace('/api/jobs/', '');
      const job = jobsById[id];
      if (job) {
        return new Response(JSON.stringify(job), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
    }
    if (path === '/api/jobs') {
      return new Response(JSON.stringify({ ok: true, jobs: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (path === '/api/sources/topics') {
      return new Response(JSON.stringify({ ok: true, topics: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (path === '/api/saved-reels') {
      return new Response(JSON.stringify({ ok: true, reels: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
}

describe('Analysis results rendering', () => {
  beforeEach(() => {
    const uid = 'vitest_analysis_user';
    localStorage.setItem(`aibrand-tour-done-${uid}`, '1');
    (globalThis as Record<string, unknown>).__E2E_TEST_USER__ = {
      uid,
      email: 'test@example.com',
      displayName: 'Test User',
      metadata: { lastSignInTime: '2026-11-12T09:00:00Z' },
      providerData: [],
      getIdToken: async () => 'fake-token',
    };
  });

  afterEach(() => {
    delete (globalThis as Record<string, unknown>).__E2E_TEST_USER__;
    localStorage.clear();
    vi.restoreAllMocks();
  });

  test('renders profile job with pools, source breakdown, and topics sorted by views', async () => {
    setupMockFetch({ job_profile_1: profileJobFixture });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_profile_1']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText('Ẩm thực')).toBeInTheDocument();
    });

    expect(screen.getByText(/2 kênh · 5 reel/)).toBeInTheDocument();
    expect(document.querySelector('#results-analysis details')).toBeNull();
    expect(document.querySelector('#results-analysis > .sheet > div.pools')).toBeNull();
    const fbFilter = screen.getByRole('button', { name: 'facebook: 2' });
    expect(fbFilter).toHaveAttribute('aria-pressed', 'false');
    expect(document.querySelector('#results-analysis > .sheet > div.source-breakdown.muted')).toContainElement(
      fbFilter,
    );

    const titles = screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);
    expect(titles).toEqual(['High views topic', 'Low views topic']);
    expect(screen.queryByText('Transcript high')).not.toBeInTheDocument();
    expect(document.querySelector('#results-analysis .reel-analysis-details')).toBeNull();
    expect(document.querySelector('#results-analysis .copy-topic-btn')).toBeNull();
  });

  test('surfaces unanalyzed 48h profile videos with Analyze video button that starts a reel job', async () => {
    const surfaceOnlyJob = {
      id: 'job_profile_surface',
      job_kind: 'profile',
      status: 'completed',
      filename: 'all_topics.json',
      created_at: '2026-11-12T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'Ẩm thực',
          slug: 'am-thuc',
          status: 'completed',
          targets: 1,
          reels: 1,
          pool_distribution: { pool_2: 1 },
          error: null,
          notice: null,
          topics: [
            {
              title: '48h Viral Reel',
              hook: '',
              angle: '',
              why_viral: '',
              outline: [],
              format: '',
              source_urls: ['https://www.facebook.com/reel/555'],
              reel_url: 'https://www.facebook.com/reel/555',
              video_id: '555',
              platform: 'facebook',
              generated_by: 'profile',
              views: 25000,
              author_handle: 'chef_c',
              transcript: '',
            },
          ],
        },
      ],
      logs: [],
    };
    const fetchSpy = setupMockFetch({ job_profile_surface: surfaceOnlyJob });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_profile_surface']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText('48h Viral Reel')).toBeInTheDocument();
    });

    expect(screen.queryByText('💡 Transcript nội dung & Phân tích viral')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Copy cho AI/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '▶ Phân tích video' }));
    await waitFor(() => {
      const postCalls = fetchSpy.mock.calls.filter(([, init]) => init?.method === 'POST');
      expect(
        postCalls.some(([input]) =>
          (typeof input === 'string' ? input : input instanceof Request ? input.url : String(input)).includes(
            'job_kind=reel',
          ),
        ),
      ).toBe(true);
      expect(screen.getByText('Đang tải transcript và phân tích Reel…')).toBeInTheDocument();
    });
  });

  test('allows launching up to 5 concurrent jobs and disables Analyze video at 5 running jobs', async () => {
    const baseJob = {
      id: 'job_active_0',
      job_kind: 'profile',
      status: 'running',
      filename: 'all_topics.json',
      created_at: '2026-11-12T10:00:00Z',
      current_sheet: 'Ẩm thực',
      sheets: [
        {
          name: 'Ẩm thực',
          slug: 'am-thuc',
          status: 'completed',
          targets: 1,
          reels: 1,
          pool_distribution: {},
          error: null,
          notice: null,
          topics: [
            {
              title: 'Concurrent Reel',
              hook: '',
              angle: '',
              why_viral: '',
              outline: [],
              format: '',
              source_urls: ['https://www.facebook.com/reel/777'],
              reel_url: 'https://www.facebook.com/reel/777',
              video_id: '777',
              platform: 'facebook',
              generated_by: 'profile',
              views: 10000,
              author_handle: 'chef_d',
              transcript: '',
            },
          ],
        },
      ],
      logs: [],
    };
    const fiveRunningJobs = Array.from({ length: 5 }, (_, i) => ({
      id: `job_active_${i}`,
      job_kind: 'reel',
      status: 'running',
      filename: `Reel ${i}`,
      created_at: '2026-11-12T10:00:00Z',
      finished_at: null,
      current_sheet: null,
      total_sheets: 1,
      completed_sheets: 0,
      total_topics: 0,
    }));

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
      const path = new URL(url, 'http://localhost').pathname;
      if (path === '/api/jobs/job_active_0') {
        return new Response(JSON.stringify(baseJob), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (path === '/api/jobs') {
        return new Response(JSON.stringify({ ok: true, jobs: fiveRunningJobs }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ok: true, topics: [], reels: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_active_0']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText('Concurrent Reel')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '▶ Phân tích video' })).toBeDisabled();
    });
  });

  test('renders saved-reel job without profile hints, preserving order', async () => {
    setupMockFetch({ job_reel_1: savedReelJobFixture });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_reel_1']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText('Reel transcript 1')).toBeInTheDocument();
    });

    const cards = Array.from(document.querySelectorAll('#results-analysis article.reel-card'));
    expect(cards).toHaveLength(2);
    expect(cards[0]).toHaveTextContent('Reel transcript 1');
    expect(cards[1]).toHaveTextContent('Reel transcript 2');
    expect(screen.queryByRole('heading', { level: 3 })).not.toBeInTheDocument();
    expect(screen.getByText('333')).toBeInTheDocument();
    expect(screen.queryByText('2 reel')).not.toBeInTheDocument();
    expect(document.querySelector('#results-analysis > details')).toBeNull();
    expect(document.querySelector('#results-analysis .reel-analysis-details')).not.toBeNull();
    expect(document.querySelector('#results-analysis .copy-topic-btn')).not.toBeNull();
    expect(document.querySelector('#results-analysis > .sheet > div.source-breakdown')).toBeNull();
    expect(screen.queryByText(/P1 ·/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Glasser API:/)).not.toBeInTheDocument();
  });

  test('copies transcript when clicking transcript paragraph in reel analysis details', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    Object.defineProperty(window, 'isSecureContext', {
      value: true,
      configurable: true,
    });
    setupMockFetch({ job_reel_1: savedReelJobFixture });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_reel_1']}>
        <Home />
      </MemoryRouter>,
    );

    const transcriptEl = await waitFor(() => {
      const el = document.querySelector('#results-analysis .reel-analysis-details p.transcript-text');
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });

    fireEvent.click(transcriptEl);

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('Reel transcript 1');
      expect(transcriptEl).toHaveClass('copied');
    });
  });

  test('falls back to execCommand copy when navigator.clipboard.writeText rejects', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('NotAllowedError'));
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    Object.defineProperty(window, 'isSecureContext', {
      value: true,
      configurable: true,
    });
    const execCommand = vi.fn().mockReturnValue(true);
    Object.defineProperty(document, 'execCommand', {
      value: execCommand,
      configurable: true,
    });
    setupMockFetch({ job_reel_1: savedReelJobFixture });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_reel_1']}>
        <Home />
      </MemoryRouter>,
    );

    const transcriptEl = await waitFor(() => {
      const el = document.querySelector('#results-analysis .reel-analysis-details p.transcript-text');
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });

    fireEvent.click(transcriptEl);

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('Reel transcript 1');
      expect(execCommand).toHaveBeenCalledWith('copy');
      expect(transcriptEl).toHaveClass('copied');
    });
  });

  test('uses synchronous execCommand copy first on iOS mobile', async () => {
    const originalUserAgent = navigator.userAgent;
    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)',
      configurable: true,
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    Object.defineProperty(window, 'isSecureContext', {
      value: true,
      configurable: true,
    });
    const execCommand = vi.fn().mockReturnValue(true);
    Object.defineProperty(document, 'execCommand', {
      value: execCommand,
      configurable: true,
    });
    setupMockFetch({ job_reel_1: savedReelJobFixture });

    try {
      render(
        <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_reel_1']}>
          <Home />
        </MemoryRouter>,
      );

      const transcriptEl = await waitFor(() => {
        const el = document.querySelector('#results-analysis .reel-analysis-details p.transcript-text');
        expect(el).not.toBeNull();
        return el as HTMLElement;
      });

      fireEvent.click(transcriptEl);

      expect(execCommand).toHaveBeenCalledWith('copy');
      expect(writeText).not.toHaveBeenCalled();

      await waitFor(() => {
        expect(transcriptEl).toHaveClass('copied');
      });
    } finally {
      Object.defineProperty(navigator, 'userAgent', {
        value: originalUserAgent,
        configurable: true,
      });
    }
  });

  test('renders keyword search job with 3 expanded queries, creators, and save actions', async () => {
    const keywordJobFixture = {
      id: 'job_kw_1',
      job_kind: 'keyword',
      status: 'completed',
      filename: 'gyno conditions',
      created_at: '2026-11-16T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'gyno conditions',
          slug: 'gyno-conditions',
          status: 'completed',
          targets: 1,
          reels: 1,
          pool_distribution: {},
          queries: [
            { kind: 'original', text: 'gyno conditions' },
            { kind: 'abbreviation', text: 'gynecomastia' },
            { kind: 'vi', text: 'nữ hóa tuyến vú' },
          ],
          creators: [
            {
              name: 'Dr YT',
              handle: 'dryt',
              url: 'https://www.youtube.com/@dryt',
              platform: 'youtube',
              followers: 120000,
              video_count: 1,
              top_views: 50000,
              relevance: 'direct',
              why_relevant: 'Covers gynecomastia directly.',
            },
            {
              name: 'Off Topic Creator',
              handle: 'offtopic',
              url: 'https://www.youtube.com/@offtopic',
              platform: 'youtube',
              followers: 50000,
              video_count: 1,
              top_views: 10000,
              relevance: 'off_topic',
              why_relevant: 'Unrelated music channel.',
            },
          ],
          error: null,
          notice: null,
          topics: [
            {
              title: 'Gynecomastia Explained',
              hook: '',
              angle: '',
              why_viral: '',
              outline: [],
              format: 'youtube',
              source_urls: ['https://www.youtube.com/watch?v=yt1'],
              reel_url: 'https://www.youtube.com/watch?v=yt1',
              platform: 'youtube',
              matched_query: 'gynecomastia',
              author_name: 'Dr YT',
              author_handle: 'dryt',
              author_url: 'https://www.youtube.com/@dryt',
              generated_by: 'glasser',
              views: 50000,
            },
          ],
        },
      ],
      logs: [],
    };

    const fetchSpy = setupMockFetch({ job_kw_1: keywordJobFixture });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_kw_1']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText('Original: gyno conditions')).toBeInTheDocument();
    });

    expect(screen.getByText('Abbr: gynecomastia')).toBeInTheDocument();
    expect(screen.getByText('VI: nữ hóa tuyến vú')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Dr YT/i })).toHaveAttribute('href', 'https://www.youtube.com/@dryt');
    expect(screen.getByText('120K followers')).toBeInTheDocument();
    expect(screen.queryByText('direct')).not.toBeInTheDocument();
    expect(screen.queryByText(/Off Topic Creator/)).not.toBeInTheDocument();
    expect(screen.getByText('Covers gynecomastia directly.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Copy cho AI/i })).not.toBeInTheDocument();

    expect(document.querySelector('#results-analysis > details > div > details > summary')).toBeNull();
    expect(document.querySelector('details.keyword-subpanel')).toBeNull();
    const subpanels = document.querySelectorAll('.keyword-subpanel');
    expect(subpanels).toHaveLength(1);
    expect(document.querySelector('.keyword-subpanel .creator-swipe-gallery')).toBeInTheDocument();
    expect(document.querySelector('.keyword-subpanel .creator-list')).toBeNull();
    expect(document.querySelector('.keyword-subpanel-head button.ghost.small')).toBeNull();
    expect(document.querySelector('.topics-carousel')).not.toBeInTheDocument();

    expect(screen.queryByRole('button', { name: 'Thêm tất cả kênh' })).toBeNull();
    expect(document.querySelector('.keyword-subpanel-head button')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Lưu tất cả video' })).not.toBeInTheDocument();

    // Swiping right (Like) adds creator to Library (/api/sources/topics) and finishes deck
    fireEvent.click(screen.getByRole('button', { name: 'Thích' }));

    await waitFor(() => {
      const postUrls = fetchSpy.mock.calls
        .filter(([, init]) => init?.method === 'POST')
        .map(([input]) => (typeof input === 'string' ? input : input instanceof Request ? input.url : String(input)));
      expect(postUrls.some((u) => u.includes('/api/sources/topics'))).toBe(true);
    });

    // Clicking Analyze at the end of swipe starts a profile analysis job on the liked creators
    const analyzeLikedBtn = await screen.findByRole('button', { name: /Phân tích 1 kênh đã thích/i });
    fireEvent.click(analyzeLikedBtn);
    await waitFor(() => {
      const postCalls = fetchSpy.mock.calls.filter(([, init]) => init?.method === 'POST');
      expect(
        postCalls.some(([input]) =>
          (typeof input === 'string' ? input : input instanceof Request ? input.url : String(input)).includes(
            'job_kind=profile',
          ),
        ),
      ).toBe(true);
    });
  });

  test('toggles platform filter buttons in keyword search results', async () => {
    const multiPlatformKeywordJob = {
      id: 'job_kw_filter',
      job_kind: 'keyword',
      status: 'completed',
      filename: 'gyno conditions',
      created_at: '2026-11-16T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'gyno conditions',
          slug: 'gyno-conditions',
          status: 'completed',
          targets: 2,
          reels: 2,
          pool_distribution: {},
          queries: [{ kind: 'original', text: 'gyno conditions' }],
          creators: [
            {
              name: 'Dr YT',
              handle: 'dryt',
              url: 'https://www.youtube.com/@dryt',
              platform: 'youtube',
              followers: 120000,
              video_count: 1,
              top_views: 50000,
              relevance: 'direct',
              why_relevant: 'Covers gynecomastia directly.',
            },
            {
              name: 'Off Topic Creator',
              handle: 'offtopic',
              url: 'https://www.youtube.com/@offtopic',
              platform: 'youtube',
              followers: 50000,
              video_count: 1,
              top_views: 10000,
              relevance: 'off_topic',
              why_relevant: 'Unrelated music channel.',
            },
            {
              name: 'TT Doc',
              handle: 'ttdoc',
              url: 'https://www.tiktok.com/@ttdoc',
              platform: 'tiktok',
              followers: 80000,
              video_count: 1,
              top_views: 90000,
            },
          ],
          error: null,
          notice: null,
          topics: [
            {
              title: 'YT Gyno Video',
              hook: '',
              angle: '',
              why_viral: '',
              outline: [],
              format: 'youtube',
              source_urls: ['https://www.youtube.com/watch?v=yt1'],
              reel_url: 'https://www.youtube.com/watch?v=yt1',
              platform: 'youtube',
              author_name: 'Dr YT',
              author_handle: 'dryt',
              generated_by: 'glasser',
              views: 50000,
            },
            {
              title: 'TT Gyno Video',
              hook: '',
              angle: '',
              why_viral: '',
              outline: [],
              format: 'tiktok',
              source_urls: ['https://www.tiktok.com/@ttdoc/video/123'],
              reel_url: 'https://www.tiktok.com/@ttdoc/video/123',
              platform: 'tiktok',
              author_name: 'TT Doc',
              author_handle: 'ttdoc',
              generated_by: 'glasser',
              views: 90000,
            },
          ],
        },
      ],
      logs: [],
    };

    setupMockFetch({ job_kw_filter: multiPlatformKeywordJob });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_kw_filter']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole('link', { name: /Dr YT/i })).toBeInTheDocument();
    });

    const ytBtn = screen.getByRole('button', { name: 'youtube: 1' });
    const ttBtn = screen.getByRole('button', { name: 'tiktok: 1' });
    expect(ytBtn).toHaveAttribute('aria-pressed', 'false');
    expect(ttBtn).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('link', { name: /Dr YT/i })).toBeInTheDocument();

    // Filter to TikTok only -> shows TT Doc
    ttBtn.click();
    await waitFor(() => {
      expect(ttBtn).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByRole('link', { name: /TT Doc/i })).toBeInTheDocument();
      expect(screen.queryByRole('link', { name: /Dr YT/i })).not.toBeInTheDocument();
    });

    // Toggle TikTok off -> restores Dr YT
    ttBtn.click();
    await waitFor(() => {
      expect(ttBtn).toHaveAttribute('aria-pressed', 'false');
      expect(screen.getByRole('link', { name: /Dr YT/i })).toBeInTheDocument();
    });
  });

  test('merges history into flat #results-analysis with job kind filter', async () => {
    const onSelectJob = vi.fn();
    const baseProps = {
      keyword: '',
      onKeywordChange: vi.fn(),
      onSearchKeyword: vi.fn(),
      blocked: false,
      error: null,
      starting: false,
      jobId: null,
      job: null,
      visibleHistory: [
        {
          id: 'job_kw_1',
          job_kind: 'keyword' as const,
          status: 'completed' as const,
          filename: 'skincare',
          created_at: '2026-11-12T10:00:00Z',
          finished_at: null,
          current_sheet: null,
          total_sheets: 1,
          completed_sheets: 1,
          total_topics: 3,
        },
        {
          id: 'job_profile_1',
          job_kind: 'profile' as const,
          status: 'completed' as const,
          filename: 'all_topics.json',
          created_at: '2026-11-12T10:00:00Z',
          finished_at: null,
          current_sheet: null,
          total_sheets: 1,
          completed_sheets: 1,
          total_topics: 2,
        },
      ],
      onSelectJob,
      onDeleteJob: vi.fn(),
      tourDemoId: '',
      copiedKey: null,
      onCopyTopic: vi.fn(),
      onAddCreator: vi.fn(),
      onGoToLibrary: vi.fn(),
    };

    const { rerender } = render(<AnalyzerTab {...baseProps} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Lịch sử phân tích' }));
    expect(screen.queryByRole('heading', { name: 'Khám phá brand' })).not.toBeInTheDocument();
    expect(document.querySelector('#results-analysis > .panel-head')).not.toBeInTheDocument();
    expect(screen.getAllByText('Xem kết quả')).toHaveLength(2);

    expect(screen.queryByRole('button', { name: /^Tất cả \(/i })).toBeNull();
    // Filter by job kind
    fireEvent.click(screen.getByRole('button', { name: /^brand \(1\)$/i }));
    await waitFor(() => {
      expect(screen.getByText('skincare')).toBeInTheDocument();
      expect(screen.queryByText('all_topics.json')).not.toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: /^brand \(1\)$/i }));
    await waitFor(() => {
      expect(screen.getAllByText('Xem kết quả')).toHaveLength(2);
    });

    // JobResult view renders flat inside #results-analysis without outer collapse button
    rerender(<AnalyzerTab {...baseProps} jobId="job_profile_1" job={profileJobFixture as never} />);
    expect(document.querySelector('#results-analysis .panel-collapse-btn')).not.toBeInTheDocument();
    expect(screen.getByText('100%')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Lịch sử chạy/i }));
    expect(onSelectJob).toHaveBeenCalledWith(null);
  });

  test('advances #results-analysis > div.bar with ongoing progress and reaches 100% on completion', () => {
    const runningJob = {
      id: 'job_progress_1',
      job_kind: 'reel' as const,
      status: 'running' as const,
      filename: 'progress_test.json',
      created_at: '2026-11-12T10:00:00Z',
      current_sheet: 'Topic A',
      sheets: [
        {
          name: 'Topic A',
          slug: 'topic-a',
          status: 'running' as const,
          targets: 2,
          reels: 0,
          pool_distribution: {},
          topics: [],
          error: null,
          notice: null,
        },
      ],
      logs: [{ at: '2026-11-12T10:00:01Z', sheet: 'Topic A', message: '[1/1] Bắt đầu sheet Topic A' }],
    };

    const baseProps = {
      keyword: '',
      onKeywordChange: vi.fn(),
      onSearchKeyword: vi.fn(),
      blocked: false,
      error: null,
      starting: false,
      jobId: 'job_progress_1',
      job: runningJob,
      visibleHistory: [],
      onSelectJob: vi.fn(),
      onDeleteJob: vi.fn(),
      tourDemoId: '',
      copiedKey: null,
      onCopyTopic: vi.fn(),
      onAddCreator: vi.fn(),
      onGoToLibrary: vi.fn(),
    };

    const { rerender } = render(<AnalyzerTab {...baseProps} />);
    const bar = document.querySelector('#results-analysis > div.bar')!;
    expect(bar).toHaveClass('running');

    // Stage 1: Collect/scrape logs stay within <= 20%
    rerender(
      <AnalyzerTab
        {...baseProps}
        job={{
          ...runningJob,
          logs: [
            ...runningJob.logs,
            { at: '2026-11-12T10:00:02Z', sheet: 'Topic A', message: '[1/2] Querying chan1...' },
            { at: '2026-11-12T10:00:03Z', sheet: 'Topic A', message: '[cache] Dùng cache (5 reel) cho chan1' },
            { at: '2026-11-12T10:00:04Z', sheet: 'Topic A', message: '[2/2] Querying chan2...' },
          ],
        }}
      />,
    );
    const collectPct = Number(bar.getAttribute('aria-valuenow'));
    expect(collectPct).toBeGreaterThan(0);
    expect(collectPct).toBeLessThanOrEqual(20);

    // Stage 2: Transcript logs advance into 20%..55%
    const transcriptLogs = [
      ...runningJob.logs,
      { at: '2026-11-12T10:00:05Z', sheet: 'Topic A', message: '[*] Đang tải transcript từ Glasser cho 4 video...' },
      { at: '2026-11-12T10:00:07Z', sheet: 'Topic A', message: '[2/4] Đang xử lý @creator: reel title' },
    ];
    rerender(
      <AnalyzerTab
        {...baseProps}
        job={{
          ...runningJob,
          logs: transcriptLogs,
        }}
      />,
    );
    const transcriptPct = Number(bar.getAttribute('aria-valuenow'));
    expect(transcriptPct).toBeGreaterThan(20);
    expect(transcriptPct).toBeLessThanOrEqual(55);

    // Stage 3: ACP analyze / reels advance into 55%..95%
    rerender(
      <AnalyzerTab
        {...baseProps}
        job={{
          ...runningJob,
          sheets: [{ ...runningJob.sheets[0], reels: 4 }],
          logs: [
            ...transcriptLogs,
            { at: '2026-11-12T10:00:10Z', sheet: 'Topic A', message: 'Gọi harness Agy qua ACP...' },
          ],
        }}
      />,
    );
    const acpPct = Number(bar.getAttribute('aria-valuenow'));
    expect(acpPct).toBeGreaterThan(55);
    expect(acpPct).toBeLessThanOrEqual(95);

    // Stage 4: Completion reaches 100%
    rerender(
      <AnalyzerTab
        {...baseProps}
        job={{
          ...runningJob,
          status: 'completed',
          current_sheet: null,
          sheets: [{ ...runningJob.sheets[0], status: 'completed', reels: 4 }],
        }}
      />,
    );
    expect(bar).not.toHaveClass('running');
    expect(Number(bar.getAttribute('aria-valuenow'))).toBe(100);
    expect(screen.getByText('100%')).toBeInTheDocument();
  });

  test('advances profile crawl progress bar past 20% during collect stage', () => {
    const profileJob = {
      id: 'job_profile_progress_1',
      job_kind: 'profile' as const,
      status: 'running' as const,
      filename: 'profile_progress.json',
      created_at: '2026-11-12T10:00:00Z',
      current_sheet: 'Creators',
      sheets: [
        {
          name: 'Creators',
          slug: 'creators',
          status: 'running' as const,
          targets: 4,
          reels: 0,
          pool_distribution: {},
          topics: [],
          error: null,
          notice: null,
        },
      ],
      logs: [{ at: '2026-11-12T10:00:01Z', sheet: 'Creators', message: '[1/1] Bắt đầu sheet Creators' }],
    };

    const { rerender } = render(
      <AnalyzerTab
        blocked={false}
        error={null}
        starting={false}
        jobId="job_profile_progress_1"
        job={profileJob}
        visibleHistory={[]}
        onSelectJob={vi.fn()}
        onDeleteJob={vi.fn()}
        tourDemoId=""
        copiedKey={null}
        onCopyTopic={vi.fn()}
        onAddCreator={vi.fn()}
        onGoToLibrary={vi.fn()}
      />,
    );
    const bar = document.querySelector('#results-analysis > div.bar')!;
    const initialPct = Number(bar.getAttribute('aria-valuenow'));
    expect(initialPct).toBeGreaterThan(0);
    expect(initialPct).toBeLessThan(30);

    rerender(
      <AnalyzerTab
        blocked={false}
        error={null}
        starting={false}
        jobId="job_profile_progress_1"
        job={{
          ...profileJob,
          logs: [
            ...profileJob.logs,
            { at: '2026-11-12T10:00:03Z', sheet: 'Creators', message: '[1/4] Querying creator1...' },
            { at: '2026-11-12T10:00:05Z', sheet: 'Creators', message: '[2/4] Querying creator2...' },
            { at: '2026-11-12T10:00:07Z', sheet: 'Creators', message: '[3/4] Querying creator3...' },
          ],
        }}
        visibleHistory={[]}
        onSelectJob={vi.fn()}
        onDeleteJob={vi.fn()}
        tourDemoId=""
        copiedKey={null}
        onCopyTopic={vi.fn()}
        onAddCreator={vi.fn()}
        onGoToLibrary={vi.fn()}
      />,
    );

    const crawlPct = Number(bar.getAttribute('aria-valuenow'));
    expect(crawlPct).toBeGreaterThan(40);
    expect(crawlPct).toBeLessThanOrEqual(70);
  });

  test('renders BrandPanel with Nhân hiệu question and saves to /api/user/profile', async () => {
    render(<BrandPanel />);
    const input = screen.getByLabelText(/Nhân hiệu:/i) as HTMLInputElement;
    expect(screen.getByText(/Khi nhắc tới bạn, mọi người sẽ nhớ tới gì\?/i)).toBeInTheDocument();

    input.value = 'Chuyên gia nấu ăn 15 phút';
    screen.getByRole('button', { name: 'Cập nhật Brand' }).click();
    await waitFor(() => {
      expect(localStorage.getItem('aibrand_brand_profile')).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Cập nhật Brand' })).toBeInTheDocument();
      expect(document.querySelector('ion-toast')).toHaveAttribute('message', 'Đã cập nhật Brand');
    });
  });

  test('renders Copy Edit button on video card and triggers onCopyEdit', () => {
    const onCopyEdit = vi.fn();
    const job = {
      id: 'job_copy_edit',
      job_kind: 'profile' as const,
      status: 'completed' as const,
      filename: 'test.json',
      created_at: '2026-11-12T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'Skincare',
          slug: 'skincare',
          status: 'completed' as const,
          targets: 1,
          reels: 1,
          pool_distribution: {},
          topics: [
            {
              title: 'Sample Viral Edit',
              hook: 'Hook',
              angle: 'Angle',
              why_viral: 'Viral',
              outline: [],
              format: 'Reels',
              source_urls: ['https://www.facebook.com/reel/123456'],
              generated_by: 'agent' as const,
            },
          ],
          error: null,
        },
      ],
      logs: [],
    };

    render(
      <AnalyzerTab
        blocked={false}
        error={null}
        starting={false}
        jobId="job_copy_edit"
        job={job}
        visibleHistory={[]}
        onSelectJob={vi.fn()}
        onDeleteJob={vi.fn()}
        tourDemoId=""
        copiedKey={null}
        onCopyTopic={vi.fn()}
        onCopyEdit={onCopyEdit}
        onAddCreator={vi.fn()}
        onGoToLibrary={vi.fn()}
      />,
    );

    const copyEditBtn = screen.getByRole('button', { name: 'Copy Edit' });
    expect(copyEditBtn).toBeInTheDocument();
    copyEditBtn.click();
    expect(onCopyEdit).toHaveBeenCalledTimes(1);
    expect(onCopyEdit.mock.calls[0][0].title).toBe('Sample Viral Edit');
  });

  test('signs out and opens login modal when URL job_id belongs to another account (404)', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
      const path = new URL(url, 'http://localhost').pathname;
      if (path === '/api/jobs/job_other_user') {
        return new Response(JSON.stringify({ error: 'Not found' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (path === '/api/jobs') {
        return new Response(JSON.stringify({ ok: true, jobs: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ok: true, topics: [], reels: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const signOutSpy = vi.spyOn(firebaseMod, 'signOut').mockResolvedValue();

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_other_user']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(signOutSpy).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByRole('heading', { name: 'Đăng nhập tài khoản' })).toBeInTheDocument();
  });

  test('suppresses auto-tour and renders result when URL has job_id even if tour is not completed', async () => {
    localStorage.clear();
    setupMockFetch({ job_profile_1: profileJobFixture });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_profile_1']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText('Ẩm thực')).toBeInTheDocument();
    });
    expect(document.querySelector('.tour-popover')).toBeNull();
  });

  test('renders hashtag analysis job in history with copy-all action', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });

    const hashtagJob = {
      id: 'job_hashtag_1',
      job_kind: 'hashtag' as const,
      status: 'completed' as const,
      filename: 'skincare',
      created_at: '2026-12-02T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'skincare',
          slug: 'skincare',
          status: 'completed' as const,
          targets: 0,
          reels: 1,
          pool_distribution: {},
          queries: [{ kind: 'original', text: 'skincare' }],
          hashtags: [{ hashtag: '#skincare', tiktok_views: 1500000 }],
          hashtag_list: ['#skincare'],
          topics: [],
          error: null,
        },
      ],
      logs: [],
    };

    render(
      <AnalyzerTab
        blocked={false}
        error={null}
        starting={false}
        jobId="job_hashtag_1"
        job={hashtagJob}
        visibleHistory={[]}
        onSelectJob={vi.fn()}
        onDeleteJob={vi.fn()}
        tourDemoId=""
        copiedKey={null}
        onCopyTopic={vi.fn()}
        onAddCreator={vi.fn()}
        onGoToLibrary={vi.fn()}
      />,
    );

    expect(screen.getByText('#skincare')).toBeInTheDocument();
    expect(screen.getByText('1.5M')).toBeInTheDocument();
    screen.getByRole('button', { name: /Sao chép tất cả hashtag|Copy all hashtags/i }).click();
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('#skincare'));
  });

  test('separates reel transcription and viral analysis into tabs, hides missing tab, and opens teleprompter', async () => {
    const reelJob: Job = {
      id: 'job_reel_tabs',
      job_kind: 'reel',
      status: 'completed',
      filename: 'Reel tabs test',
      created_at: '2026-04-06T00:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'Reel tabs',
          slug: 'reel-tabs',
          status: 'completed',
          targets: 1,
          reels: 2,
          pool_distribution: {},
          topics: [
            {
              title: 'Transcript only reel',
              reel_url: 'https://www.facebook.com/reel/111',
              platform: 'facebook',
              transcript: 'Teleprompter script line one',
              hook: '',
              angle: '',
              why_viral: '',
              outline: [],
              format: '',
              generated_by: 'agent',
              prompt: '',
              source_urls: [],
            },
            {
              title: 'Viral only reel',
              reel_url: 'https://www.facebook.com/reel/222',
              platform: 'facebook',
              hook: '',
              angle: '',
              why_viral: 'Strong curiosity gap',
              outline: [],
              format: '',
              generated_by: 'agent',
              prompt: '',
              source_urls: [],
            },
          ],
          error: null,
        },
      ],
      logs: [],
    };

    render(
      <AnalyzerTab
        blocked={false}
        error={null}
        starting={false}
        jobId="job_reel_tabs"
        job={reelJob}
        visibleHistory={[]}
        onSelectJob={vi.fn()}
        onDeleteJob={vi.fn()}
        tourDemoId=""
        copiedKey={null}
        onCopyTopic={vi.fn()}
        onAddCreator={vi.fn()}
        onGoToLibrary={vi.fn()}
      />,
    );

    const cards = document.querySelectorAll('#results-analysis article.reel-card');
    expect(cards).toHaveLength(2);

    // Card 1: only transcription tab is shown
    const card1Tabs = Array.from(cards[0].querySelectorAll('[role="tab"]')).map((el) => el.textContent);
    expect(card1Tabs).toEqual(['Transcript']);
    expect(cards[0].querySelector('.teleprompter-launch-btn')).not.toBeNull();

    // Card 2: only viral analysis tab is shown
    const card2Tabs = Array.from(cards[1].querySelectorAll('[role="tab"]')).map((el) => el.textContent);
    expect(card2Tabs).toEqual(['Phân tích viral']);
    expect(cards[1].querySelector('.teleprompter-launch-btn')).toBeNull();

    // Launch fullscreen teleprompter from card 1 and close it
    fireEvent.click(cards[0].querySelector('.teleprompter-launch-btn')!);
    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Teleprompter script line one');
    expect(dialog).toHaveTextContent('150');
    fireEvent.click(screen.getByRole('button', { name: 'Đóng' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  test('splits wall-of-text transcript into spaced teleprompter lines and accounts for punctuation pacing', () => {
    const wall =
      'First sentence is short. Second sentence has a very long clause with many words, and then another clause that keeps going for a bit.';
    const lines = splitTeleprompterLines(wall);
    expect(lines.length).toBeGreaterThanOrEqual(3);
    expect(estimateSpeakingSeconds(lines, 150)).toBeGreaterThan(estimateSpeakingSeconds(lines, 240));
  });

  test('renders separate mode classes for all 4 history modes and decouples hashtag from keyword', () => {
    const commonProps = {
      blocked: false,
      error: null,
      starting: false,
      onSelectJob: vi.fn(),
      onDeleteJob: vi.fn(),
      tourDemoId: '',
      copiedKey: null,
      onCopyTopic: vi.fn(),
      onAddCreator: vi.fn(),
      onGoToLibrary: vi.fn(),
    };

    const historyItems = [
      {
        id: 'h_kw',
        job_kind: 'keyword' as const,
        status: 'completed' as const,
        filename: 'kw_run',
        created_at: '2026-12-01T10:00:00Z',
        finished_at: null,
        current_sheet: null,
        total_sheets: 1,
        completed_sheets: 1,
        total_topics: 2,
      },
      {
        id: 'h_prof',
        job_kind: 'profile' as const,
        status: 'completed' as const,
        filename: 'prof_run',
        created_at: '2026-12-01T10:00:00Z',
        finished_at: null,
        current_sheet: null,
        total_sheets: 1,
        completed_sheets: 1,
        total_topics: 3,
      },
      {
        id: 'h_reel',
        job_kind: 'reel' as const,
        status: 'completed' as const,
        filename: 'reel_run',
        created_at: '2026-12-01T10:00:00Z',
        finished_at: null,
        current_sheet: null,
        total_sheets: 1,
        completed_sheets: 1,
        total_topics: 1,
      },
      {
        id: 'h_hash',
        job_kind: 'hashtag' as const,
        status: 'completed' as const,
        filename: 'hash_run',
        created_at: '2026-12-01T10:00:00Z',
        finished_at: null,
        current_sheet: null,
        total_sheets: 1,
        completed_sheets: 1,
        total_topics: 0,
      },
    ];

    const { rerender } = render(
      <AnalyzerTab {...commonProps} forceView="history" jobId={null} job={null} visibleHistory={historyItems} />,
    );

    expect(document.querySelector('.history-card.mode-keyword')).toBeInTheDocument();
    expect(document.querySelector('.history-card.mode-profile')).toBeInTheDocument();
    expect(document.querySelector('.history-card.mode-reel')).toBeInTheDocument();
    expect(document.querySelector('.history-card.mode-hashtag')).toBeInTheDocument();

    const makeJob = (kind: 'keyword' | 'profile' | 'reel' | 'hashtag'): Job => ({
      id: `job_${kind}`,
      job_kind: kind,
      status: 'completed',
      filename: `${kind}.json`,
      created_at: '2026-12-01T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'Sheet 1',
          slug: 'sheet-1',
          status: 'completed',
          targets: 1,
          reels: 1,
          pool_distribution: {},
          hashtags: kind === 'hashtag' ? [{ hashtag: '#skincare', tiktok_views: 1000 }] : undefined,
          hashtag_list: kind === 'hashtag' ? ['#skincare'] : undefined,
          topics: [],
          error: null,
        },
      ],
      logs: [],
    });

    const { container } = render(
      <AnalyzerTab
        blocked={false}
        error={null}
        starting={false}
        jobId="job_kw_1"
        job={makeJob('keyword')}
        visibleHistory={historyItems}
        onSelectJob={vi.fn()}
        onDeleteJob={vi.fn()}
        tourDemoId=""
        copiedKey={null}
        onCopyTopic={vi.fn()}
        onAddCreator={vi.fn()}
        onGoToLibrary={vi.fn()}
      />,
    );
    expect(container.querySelector('.sheet.mode-keyword')).toBeInTheDocument();

    for (const kind of ['profile', 'reel', 'hashtag'] as const) {
      rerender(
        <AnalyzerTab
          {...commonProps}
          forceView="history"
          jobId={`job_${kind}`}
          job={makeJob(kind)}
          visibleHistory={historyItems}
        />,
      );
      expect(document.querySelector(`.sheet.mode-${kind}`)).toBeInTheDocument();
      if (kind === 'hashtag') {
        expect(document.querySelector('.hashtag-subpanel')).toBeInTheDocument();
        expect(document.querySelector('.hashtag-row')).toBeInTheDocument();
        expect(document.querySelector('.keyword-subpanel')).toBeNull();
        expect(document.querySelector('.creator-row')).toBeNull();
      }
    }
  });

  test('renders Tinder-style swipe deck with 3 top video pictures and saves liked choices to brand profile', async () => {
    const swipeJob = {
      id: 'job_kw_swipe',
      job_kind: 'keyword' as const,
      status: 'completed' as const,
      filename: 'skincare',
      created_at: '2026-12-03T10:00:00Z',
      current_sheet: null,
      sheets: [
        {
          name: 'skincare',
          slug: 'skincare',
          status: 'completed' as const,
          targets: 2,
          reels: 6,
          pool_distribution: {},
          queries: [{ kind: 'original', text: 'skincare' }],
          creators: [
            {
              name: 'Glow Lab',
              handle: 'glowlab',
              url: 'https://www.youtube.com/@glowlab',
              platform: 'youtube',
              followers: 150000,
              video_count: 3,
              top_views: 95000,
              why_relevant: 'Minimalist skincare routines.',
              top_videos: [
                {
                  title: 'Morning routine',
                  url: 'https://www.youtube.com/watch?v=vid1',
                  thumbnail_url: 'https://i.ytimg.com/vi/vid1/hqdefault.jpg',
                  views: 95000,
                },
                {
                  title: 'Sunscreen test',
                  url: 'https://www.youtube.com/watch?v=vid2',
                  thumbnail_url: 'https://i.ytimg.com/vi/vid2/hqdefault.jpg',
                  views: 62000,
                },
                {
                  title: 'Cleanser review',
                  url: 'https://www.youtube.com/watch?v=vid3',
                  thumbnail_url: 'https://i.ytimg.com/vi/vid3/hqdefault.jpg',
                  views: 41000,
                },
              ],
            },
            {
              name: 'Derm Daily',
              handle: 'dermdaily',
              url: 'https://www.tiktok.com/@dermdaily',
              platform: 'tiktok',
              followers: 80000,
              video_count: 1,
              top_views: 50000,
              why_relevant: 'Quick derm tips.',
              top_videos: [
                {
                  title: 'Retinol 101',
                  url: 'https://www.tiktok.com/@dermdaily/video/1',
                  thumbnail_url: 'https://example.com/thumb1.jpg',
                  views: 50000,
                },
              ],
            },
          ],
          topics: [],
          error: null,
        },
      ],
      logs: [],
    };

    const fetchSpy = setupMockFetch({ job_kw_swipe: swipeJob });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_kw_swipe']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole('link', { name: /Glow Lab/i })).toBeInTheDocument();
    });

    const activeCard = document.querySelector('.creator-swipe-card:not(.is-next)')!;
    expect(activeCard.querySelectorAll('.creator-swipe-thumb')).toHaveLength(3);
    expect(activeCard.querySelectorAll('img')).toHaveLength(3);
    expect(screen.getByText('1 / 2')).toBeInTheDocument();

    // Swipe right (Like) on Glow Lab -> saves to /api/user/profile brand.liked_brands
    fireEvent.click(screen.getByRole('button', { name: 'Thích' }));

    await waitFor(() => {
      expect(screen.getByRole('link', { name: /Derm Daily/i })).toBeInTheDocument();
      expect(screen.getByText('2 / 2')).toBeInTheDocument();
      const profilePosts = fetchSpy.mock.calls.filter(([input, init]) => {
        const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
        return url.includes('/api/user/profile') && init?.method === 'POST';
      });
      expect(profilePosts.length).toBeGreaterThanOrEqual(1);
      const lastBody = JSON.parse(String(profilePosts[profilePosts.length - 1][1]?.body || '{}'));
      expect(lastBody.brand.liked_brands).toHaveLength(1);
      expect(lastBody.brand.liked_brands[0].name).toBe('Glow Lab');
      expect(lastBody.brand.liked_brands[0].thumbnails).toHaveLength(3);
    });

    // Switch to Library tab and back to Analyzer tab -> unmounts & remounts CreatorSwipeDeck, preserving position (2 / 2, Derm Daily) and liked count
    fireEvent.click(screen.getByRole('tab', { name: 'Thư viện' }));
    fireEvent.click(screen.getByRole('tab', { name: 'Phân tích' }));
    expect(screen.getByRole('link', { name: /Derm Daily/i })).toBeInTheDocument();
    expect(screen.getByText('2 / 2')).toBeInTheDocument();

    // Swipe left (Skip) on Derm Daily -> finishes deck
    fireEvent.click(screen.getByRole('button', { name: 'Bỏ qua' }));

    await waitFor(() => {
      expect(screen.getByText('Đã duyệt xong danh sách!')).toBeInTheDocument();
      expect(screen.getByText('Đã lưu 1/2 kênh yêu thích vào Brand Profile.')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Phân tích 1 kênh đã thích/i })).toBeInTheDocument();
    });
  });

  test('logged-out swipe creates temp user-timestamp, saves liked creator, and prompts login at end of deck', async () => {
    delete (globalThis as Record<string, unknown>).__E2E_TEST_USER__;
    const { auth } = await import('./firebase');
    Object.defineProperty(auth, 'currentUser', { get: () => null, configurable: true });
    localStorage.removeItem('aibrand_temp_user_id');
    localStorage.removeItem('aibrand_swipe_deck_guest-skincare');

    const keywordJob = {
      id: 'job_guest_swipe',
      status: 'completed',
      job_kind: 'keyword',
      created_at: '2026-12-03T10:00:00Z',
      filename: 'guest-skincare',
      sheets: [
        {
          name: 'guest-skincare',
          slug: 'guest-skincare',
          status: 'completed',
          reels: 3,
          queries: [{ kind: 'original', text: 'skincare' }],
          creators: [
            {
              name: 'Dr Guest',
              handle: 'drguest',
              url: 'https://www.youtube.com/@drguest',
              platform: 'youtube',
              followers: 50000,
              video_count: 1,
              top_views: 40000,
              why_relevant: 'Skincare advice.',
              top_videos: [],
            },
          ],
          topics: [],
          logs: [],
        },
      ],
      logs: [],
    };

    const tempHeaders: string[] = [];
    const savedPaths: string[] = [];

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
      const parsed = new URL(url, 'http://localhost');
      const headers = new Headers(init?.headers);
      const tempHdr = headers.get('X-Temp-User-Id');
      if (tempHdr) tempHeaders.push(tempHdr);
      if (init?.method === 'POST') savedPaths.push(parsed.pathname);

      if (parsed.pathname === '/api/jobs/job_guest_swipe') {
        return new Response(JSON.stringify(keywordJob), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (parsed.pathname === '/api/user/profile' || parsed.pathname === '/api/sources/topics') {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ok: true, jobs: [], topics: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_guest_swipe']}>
        <Home />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole('link', { name: /Dr Guest/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Thích' }));

    await waitFor(() => {
      expect(screen.getByText('Đã duyệt xong danh sách!')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Đăng ký \/ Đăng nhập để lưu/i })).toBeInTheDocument();
    });

    const tempId = localStorage.getItem('aibrand_temp_user_id');
    expect(tempId).toMatch(/^user-\d{10,16}$/);
    expect(tempHeaders).toContain(tempId);
    expect(savedPaths).toContain('/api/user/profile');
    expect(savedPaths).toContain('/api/sources/topics');

    fireEvent.click(screen.getByRole('button', { name: /Đăng ký \/ Đăng nhập để lưu/i }));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Đăng nhập tài khoản' })).toBeInTheDocument();
    });

    fetchSpy.mockRestore();
  });

  test('allows unauthenticated Brand Scout funnel on analyzer tab and shows Brand Scout on library tab', async () => {
    delete (globalThis as Record<string, unknown>).__E2E_TEST_USER__;

    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
      const parsed = new URL(url, 'http://localhost');
      if (parsed.pathname === '/api/brand-scout' && init?.method === 'POST') {
        return new Response(
          JSON.stringify({ ok: true, focus: 'cà phê đặc sản', model: 'auto', keywords: ['cà phê rang xay'] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      const guestJob = {
        id: 'guest_kw_1',
        job_kind: 'keyword',
        status: 'running',
        filename: 'cà phê đặc sản',
        created_at: '2026-12-03T10:00:00Z',
        current_sheet: 'cà phê đặc sản',
        sheets: [
          {
            name: 'cà phê đặc sản',
            slug: 'ca-phe-dac-san',
            status: 'running',
            targets: 2,
            reels: 0,
            pool_distribution: {},
            topics: [],
            error: null,
          },
        ],
        logs: [],
      };
      if (parsed.pathname === '/api/jobs' && init?.method === 'POST') {
        return new Response(JSON.stringify(guestJob), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (parsed.pathname === '/api/jobs/guest_kw_1') {
        return new Response(JSON.stringify(guestJob), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer']}>
        <Home />
      </MemoryRouter>,
    );

    const input = await screen.findByLabelText(/Bạn muốn tập trung vào brand nào\?|What brand you want to focus\?/i);
    expect(screen.queryByRole('heading', { name: 'Đăng nhập tài khoản' })).not.toBeInTheDocument();

    fireEvent.change(input, { target: { value: 'cà phê đặc sản' } });
    fireEvent.click(screen.getByRole('button', { name: 'Brand Scout' }));

    await waitFor(() => {
      const urls = fetchSpy.mock.calls.map(([u]) =>
        typeof u === 'string' ? u : u instanceof Request ? u.url : String(u),
      );
      expect(urls.some((u) => u.includes('/api/brand-scout'))).toBe(true);
      expect(urls.some((u) => u.includes('/api/jobs?job_kind=keyword'))).toBe(true);
      expect(screen.getByRole('tab', { name: 'Brand Scout' })).toHaveAttribute('aria-selected', 'true');
      expect(document.querySelector('#results-analysis .sheet.mode-keyword')).toBeInTheDocument();
      expect(document.querySelector('#brand-assistant > div.brand-scout-center')).toBeNull();
      expect(document.querySelector('.history-back-btn')).toBeNull();
      expect(screen.getByRole('button', { name: '← Quay lại tìm kiếm' })).toBeInTheDocument();
    });

    // Clicking Back shows the form screen with Continue -> button
    fireEvent.click(screen.getByRole('button', { name: '← Quay lại tìm kiếm' }));
    expect(document.querySelector('#brand-assistant > div.brand-scout-center')).toBeInTheDocument();
    expect(document.querySelector('#results-analysis')).toBeNull();
    const continueBtn = screen.getByRole('button', { name: 'Tiếp tục xem phân tích →' });
    fireEvent.click(continueBtn);
    expect(document.querySelector('#results-analysis .sheet.mode-keyword')).toBeInTheDocument();
    expect(document.querySelector('#brand-assistant > div.brand-scout-center')).toBeNull();

    // Also shown on Library tab for signed-in users
    (globalThis as Record<string, unknown>).__E2E_TEST_USER__ = {
      uid: 'vitest_analysis_user',
      email: 'test@example.com',
      displayName: 'Test User',
      metadata: { lastSignInTime: '2026-11-12T09:00:00Z' },
      providerData: [],
      getIdToken: async () => 'fake-token',
    };
    render(
      <MemoryRouter initialEntries={['/?tab=library']}>
        <Home />
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(document.querySelector('#library-brand-scout')).toBeInTheDocument();
    });
  });

  test('logged-out brand research caps output at 30 channels and requires login to see all', async () => {
    delete (globalThis as Record<string, unknown>).__E2E_TEST_USER__;
    const { auth } = await import('./firebase');
    Object.defineProperty(auth, 'currentUser', { get: () => null, configurable: true });
    localStorage.removeItem('aibrand_swipe_deck_guest-coffee');

    const creators = Array.from({ length: 35 }, (_, i) => ({
      name: `Coffee Channel ${i + 1}`,
      handle: `coffee${i + 1}`,
      url: `https://www.youtube.com/@coffee${i + 1}`,
      platform: 'youtube',
      followers: 10000 + i,
      video_count: 1,
      top_views: 50000 - i,
      why_relevant: 'Specialty coffee content.',
      top_videos: [],
    }));

    const keywordJob = {
      id: 'job_guest_limit_30',
      status: 'completed',
      job_kind: 'keyword',
      created_at: '2026-12-03T10:00:00Z',
      filename: 'guest-coffee',
      sheets: [
        {
          name: 'guest-coffee',
          slug: 'guest-coffee',
          status: 'completed',
          reels: 35,
          queries: [{ kind: 'original', text: 'coffee' }],
          creators: creators.slice(0, 30),
          total_creators: 35,
          creators_limited: true,
          topics: [],
          logs: [],
        },
      ],
      logs: [],
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input instanceof Request ? input.url : String(input);
      const parsed = new URL(url, 'http://localhost');
      if (parsed.pathname === '/api/jobs/job_guest_limit_30') {
        return new Response(JSON.stringify(keywordJob), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ok: true, jobs: [], topics: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    render(
      <MemoryRouter initialEntries={['/?tab=analyzer&job_id=job_guest_limit_30']}>
        <Home />
      </MemoryRouter>,
    );

    expect(await screen.findByText('35 kênh')).toBeInTheDocument();
    expect(screen.getByText('1 / 35')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Miễn phí 30 · Đăng nhập xem 35' })).toBeInTheDocument();

    for (let i = 0; i < 30; i += 1) {
      fireEvent.click(screen.getByRole('button', { name: 'Bỏ qua' }));
    }

    await waitFor(() => {
      expect(screen.getByText('Đã xem 30/35 kênh')).toBeInTheDocument();
      expect(screen.getByText('Đăng nhập để xem tất cả 35 kênh và lưu các kênh yêu thích.')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Đăng nhập để xem tất cả' }));
    expect(await screen.findByRole('heading', { name: 'Đăng nhập tài khoản' })).toBeInTheDocument();
  });
});
