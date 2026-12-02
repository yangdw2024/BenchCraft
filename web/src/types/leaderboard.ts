export type ExecutionMode = '1-shot' | 'multi-turn' | 'agentic';
export type TaskCategory = 'core-algorithm' | 'frontend-ui' | 'bugfix' | 'port' | 'fullstack';
export type CategoryFilter = 'overall' | TaskCategory;
export type TaskTier = 'sandbox' | 'verified' | 'core' | 'saturated';
export type TabId = 'models' | 'custom-arena' | 'arena' | 'tasks' | 'contributors' | 'ecosystem' | 'submit';
export type ThemeMode = 'light' | 'dark';

export interface ModelRegistryEntry {
  id: string;
  name: string;
  provider: string;
  open_weights: boolean;
  research_preview: boolean;
  released: string;
  est_cost_per_1m_tokens_usd: number | null;
  api_available: boolean;
  brand_color: string;
  monogram: string;
}

export interface TaskBreakdownItem {
  task_id: string;
  task_title: string;
  category: TaskCategory;
  sub_id: string;
  auto_pass_rate: number;
  rubric_avg: number;
  composite: number;
}

export interface ModelLeaderboardRow {
  model_id: string;
  name: string;
  provider: string;
  brand_color: string;
  monogram: string;
  open_weights: boolean;
  research_preview: boolean;
  released: string;
  api_available: boolean;
  elo: number;
  elo_ci: number;
  rank_min: number;
  rank_max: number;
  samples: number;
  tasks_covered: number;
  provisional: boolean;
  avg_task_cost_usd: number | null;
  is_pareto_frontier?: boolean;
  category_scores: Partial<Record<TaskCategory, number>>;
  task_breakdown: TaskBreakdownItem[];
}

export interface ScoreBucket {
  bucket: string;
  count: number;
}

export interface RubricCriterion {
  id: string;
  label: string;
  description: string;
}

export interface TaskReviewItem {
  sub_id: string;
  model_id: string;
  model_name: string;
  tester: string;
  submitted_at: string;
  mode: ExecutionMode;
  realism: number;
  clarity: number;
  anti_memorization: number;
  comment: string;
}

export interface TopSubmissionSummary {
  sub_id: string;
  model_id: string;
  model_name: string;
  mode: ExecutionMode;
  tester: string;
  auto_pass_rate: number;
  composite: number;
}

export interface TaskLeaderboardRow {
  id: string;
  title: string;
  category: TaskCategory;
  language: string;
  author: string;
  created_at: string;
  tier: TaskTier;
  suggested_tier: TaskTier;
  artifact_type: 'code' | 'html-single';
  artifact_entrypoint: string | null;
  samples: number;
  models_tested: number;
  tester_count: number;
  mean_score: number;
  stdev_score: number;
  discrimination_score: number;
  tester_rating: number;
  quality_score: number;
  elo_weight: number;
  score_histogram: ScoreBucket[];
  starter_zip_path: string;
  prompt_md: string;
  auto_test: {
    command: string;
    timeout_seconds: number;
    weight: number;
    runtime: string | null;
  };
  rubric: {
    weight: number;
    criteria: RubricCriterion[];
  };
  reviews: TaskReviewItem[];
  top_submissions: TopSubmissionSummary[];
}

export interface ContributorTaskRef {
  task_id: string;
  title: string;
  tier: TaskTier;
  quality_score: number;
  points: number;
}

export interface ContributorSubmissionRef {
  task_id: string;
  task_title: string;
  sub_id: string;
  model_id: string;
  model_name: string;
  mode: ExecutionMode;
  composite: number;
  submitted_at: string;
}

export interface ContributorRow {
  handle: string;
  total_points: number;
  author_points: number;
  tester_points: number;
  tasks_authored: ContributorTaskRef[];
  submissions_count: number;
  submissions_evaluated: ContributorSubmissionRef[];
  tracks_covered: ExecutionMode[];
  badges: string[];
}

export interface TestCaseResult {
  name: string;
  passed: boolean;
  duration_ms: number;
  message: string;
}

export interface EvalMetadata {
  exact_model_id: string;
  model_snapshot: string;
  temperature: number | null;
  thinking_budget: string | number | null;
  evaluated_at: string;
  environment: string;
  reproduce_command: string;
}

export interface ArtifactEntry {
  sub_id: string;
  model_id: string;
  model_name: string;
  tester: string;
  submitted_at: string;
  mode: ExecutionMode;
  turns: number;
  est_cost_usd: number | null;
  artifact_type: 'code' | 'html-single';
  entrypoint: string;
  files: string[];
  public_base_path: string;
  auto_pass_rate: number;
  rubric_scores: Record<string, number>;
  composite: number;
  comment: string;
  eval_metadata?: EvalMetadata;
  test_cases: TestCaseResult[];
}

export interface ActivityLogItem {
  type: 'submission' | 'task' | 'review';
  date: string;
  task_id: string;
  task_title: string;
  actor: string;
  summary: string;
  model_id?: string;
  model_name?: string;
  mode?: ExecutionMode;
  composite?: number;
}

export interface MaintenanceSuggestion {
  task_id: string;
  title: string;
  current_tier: TaskTier;
  suggested_tier: TaskTier;
  reason: string;
  models_tested: number;
  tester_count: number;
  mean_score: number;
  quality_score: number;
}

export interface EcosystemEntry {
  id: string;
  name: string;
  kind: 'benchmark' | 'aggregator';
  url: string;
  tagline: string;
  methodology: string;
  data_access: 'open-dataset' | 'public-api' | 'web-leaderboard' | 'openai-compatible-api';
  region: 'global' | 'cn-friendly';
  pricing: 'free' | 'freemium' | 'pay-as-you-go';
  tags: string[];
  benchcraft_note: string;
}

export interface EcosystemDirectory {
  updated_at: string;
  entries: EcosystemEntry[];
}

export interface LeaderboardPayload {
  schema_version: string;
  is_demo_dataset?: boolean;
  generated_at: string;
  git_sha: string;
  summary: {
    total_models: number;
    total_tasks: number;
    verified_or_core_tasks: number;
    total_submissions: number;
    total_contributors: number;
    recent_submissions_30d: number;
  };
  models_registry: ModelRegistryEntry[];
  models_leaderboard: Record<ExecutionMode, Record<CategoryFilter, ModelLeaderboardRow[]>>;
  tasks_leaderboard: TaskLeaderboardRow[];
  contributors_leaderboard: ContributorRow[];
  artifacts_index: Record<string, ArtifactEntry[]>;
  recent_activity_30d?: ActivityLogItem[];
  maintenance_suggestions?: MaintenanceSuggestion[];
  ecosystem_directory?: EcosystemDirectory;
}
