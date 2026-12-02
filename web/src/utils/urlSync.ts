import type { CategoryFilter, ExecutionMode, TabId, ThemeMode } from '../types/leaderboard';

export interface AppQueryState {
  tab: TabId;
  track: ExecutionMode;
  category: CategoryFilter;
  openness: 'all' | 'open';
  q: string;
  hidePreview: boolean;
  hideProvisional: boolean;
  pkA: string;
  pkB: string;
  pkTask: string;
  task: string;
  theme: ThemeMode;
  rule?: string;
}

const VALID_TABS: TabId[] = ['models', 'custom-arena', 'arena', 'tasks', 'contributors', 'ecosystem', 'submit'];
const VALID_TRACKS: ExecutionMode[] = ['1-shot', 'multi-turn', 'agentic'];
const VALID_CATEGORIES: CategoryFilter[] = [
  'overall',
  'core-algorithm',
  'frontend-ui',
  'bugfix',
  'port',
  'fullstack',
];

export function readInitialQueryState(): AppQueryState {
  const params = new URLSearchParams(window.location.search);
  const tabRaw = params.get('tab') as TabId | null;
  const trackRaw = params.get('track') as ExecutionMode | null;
  const catRaw = params.get('category') as CategoryFilter | null;
  const openRaw = params.get('openness');
  const themeRaw = params.get('theme') as ThemeMode | null;
  const storedTheme =
    typeof window !== 'undefined' ? (window.localStorage.getItem('benchcraft_theme') as ThemeMode | null) : null;

  return {
    tab: tabRaw && VALID_TABS.includes(tabRaw) ? tabRaw : 'models',
    track: trackRaw && VALID_TRACKS.includes(trackRaw) ? trackRaw : '1-shot',
    category: catRaw && VALID_CATEGORIES.includes(catRaw) ? catRaw : 'overall',
    openness: openRaw === 'open' ? 'open' : 'all',
    q: params.get('q') || '',
    hidePreview: params.get('hidePreview') === '1',
    hideProvisional: params.get('hideProvisional') === '1',
    pkA: params.get('pkA') || '',
    pkB: params.get('pkB') || '',
    pkTask: params.get('pkTask') || '',
    task: params.get('task') || '',
    theme: themeRaw === 'dark' || themeRaw === 'light' ? themeRaw : storedTheme === 'dark' ? 'dark' : 'light',
    rule: params.get('rule') || '',
  };
}

export function buildQueryString(state: AppQueryState): string {
  const params = new URLSearchParams();
  if (state.tab !== 'models') params.set('tab', state.tab);
  if (state.track !== '1-shot') params.set('track', state.track);
  if (state.category !== 'overall') params.set('category', state.category);
  if (state.openness !== 'all') params.set('openness', state.openness);
  if (state.q.trim()) params.set('q', state.q.trim());
  if (state.hidePreview) params.set('hidePreview', '1');
  if (state.hideProvisional) params.set('hideProvisional', '1');
  if (state.pkA) params.set('pkA', state.pkA);
  if (state.pkB) params.set('pkB', state.pkB);
  if (state.pkTask) params.set('pkTask', state.pkTask);
  if (state.task) params.set('task', state.task);
  if (state.rule) params.set('rule', state.rule);
  if (state.theme === 'dark') params.set('theme', 'dark');
  const s = params.toString();
  return s ? `?${s}` : '';
}

export function syncUrlToState(state: AppQueryState): void {
  const nextSearch = buildQueryString(state);
  const nextUrl = `${window.location.pathname}${nextSearch}${window.location.hash}`;
  window.history.replaceState(null, '', nextUrl);
}
