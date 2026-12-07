export type QuestionType =
  | 'single_choice'
  | 'multiple_choice'
  | 'fill_blank'
  | 'short_answer'

export type GradingStatus =
  | 'unanswered'
  | 'queued'
  | 'grading'
  | 'graded'
  | 'failed'

export type GradingVerdict = 'correct' | 'partial' | 'incorrect'

export interface SettingsResponse {
  base_url: string
  default_model: string
  agent1_model: string | null
  agent2_model: string | null
  agent3_model: string | null
  has_api_key: boolean
  api_key_preview: string
  max_conversation_chars: number
}

export type PlanningStatus = 'idle' | 'planning' | 'ready' | 'failed'

export interface Conversation {
  id: string
  title: string
  planning_status: PlanningStatus
  planning_error: string | null
  created_at: string
  updated_at: string
}

export type DocumentRole = 'study_material' | 'reference_bank'

export interface DocumentItem {
  id: string
  conversation_id: string
  filename: string
  doc_role: DocumentRole
  char_count: number
  created_at: string
}

export interface DocumentContentItem extends DocumentItem {
  content_text: string
}

export interface KnowledgeModule {
  id: string
  conversation_id: string
  title: string
  summary: string
  source_doc_ids: string[]
  source_chunk_ids: string[]
  sort_order: number
  created_at: string
}

export interface ReferenceProfile {
  style_summary: string
  covered_topics: string[]
  updated_at: string
}

export interface ToolTraceStep {
  id: string
  tool: string
  label: string
  detail?: string
  summary?: string
  ok?: boolean
  latency_ms?: number
  status?: 'running' | 'done' | 'error'
}

export interface MessageItem {
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  message_type: 'text' | 'quiz_card'
  quiz_set_id: string | null
  image_urls?: string[]
  tool_trace?: ToolTraceStep[]
  created_at: string
}

export interface QuizSetSummary {
  id: string
  conversation_id: string
  title: string
  total_count: number
  completed_batches: number
  total_batches: number
  review_rejected_count: number
  review_discarded_count: number
  recommendation_note?: string
  status: 'generating' | 'ready' | 'partial_failed' | 'failed'
  error_message: string | null
  created_at: string
}

export interface ContextUsage {
  used_tokens: number
  max_tokens: number
  usage_ratio: number
  uncompacted_messages: number
  has_summary: boolean
  context_summary: string
  compacted_this_turn: boolean
}

export interface ConversationDetail {
  conversation: Conversation
  documents: DocumentItem[]
  total_char_count: number
  modules: KnowledgeModule[]
  reference_profile: ReferenceProfile | null
  messages: MessageItem[]
  quiz_sets: QuizSetSummary[]
  context_usage?: ContextUsage | null
}

export interface ChatMessageResponse {
  user_message: MessageItem
  assistant_message: MessageItem
  modules: KnowledgeModule[]
  documents: DocumentItem[]
  planning_status: PlanningStatus
  reference_profile: ReferenceProfile | null
  quiz_set: QuizSetSummary | null
  context_usage?: ContextUsage | null
}

export interface RubricPoint {
  point: string
  weight: number
}

export interface SourceCitation {
  filename: string
  heading_path: string
  excerpt: string
}

export interface QuestionAttempt {
  id: string
  question_id: string
  user_answer: string | string[] | null
  grading_status: GradingStatus
  grading_source: 'local_rule' | 'llm'
  verdict: GradingVerdict | null
  score: number | null
  explanation: string | null
  hit_points: string[]
  missed_points: string[]
  used_tool_lookup: boolean
  source_citations: SourceCitation[]
  error_message: string | null
  submitted_at: string | null
  graded_at: string | null
}

export interface QuestionDetail {
  id: string
  quiz_set_id: string
  module_id: string | null
  module_title: string
  question_type: QuestionType
  stem: string
  options: string[] | null
  correct_answer: string | string[]
  answer_hint: string
  rubric_points: RubricPoint[] | null
  sort_order: number
  attempt: QuestionAttempt
}

export interface QuizSetDetail {
  quiz_set: QuizSetSummary
  questions: QuestionDetail[]
}

export interface SubmitAnswerResponse {
  question_id: string
  grading_status: 'queued' | 'graded'
  grading_source: 'local_rule' | 'llm'
  verdict: GradingVerdict | null
  score: number | null
  explanation: string | null
  submitted_at: string
}

export interface RoleUsageItem {
  agent_role: string
  calls: number
  input_tokens: number
  cached_tokens: number
  output_tokens: number
  estimated_cost: number
}

export interface UsageSummary {
  conversation_id: string
  total_calls: number
  input_tokens: number
  cached_tokens: number
  output_tokens: number
  cache_hit_rate: number
  estimated_cost: number
  by_role: RoleUsageItem[]
}

export interface WrongQuestionItem {
  question_id: string
  quiz_set_id: string
  quiz_set_title: string
  module_id: string | null
  module_title: string
  question_type: QuestionType
  stem: string
  options: string[] | null
  correct_answer: string | string[]
  user_answer: string | string[] | null
  verdict: string
  score: number | null
  explanation: string | null
}

export interface ModuleAccuracyItem {
  module_title: string
  answered_count: number
  correct_count: number
  accuracy: number
  avg_score: number
}

export interface ReviewResponse {
  conversation_id: string
  wrong_questions: WrongQuestionItem[]
  module_stats: ModuleAccuracyItem[]
}

export interface LocalExportResponse {
  file_path: string
  filename: string
  question_count: number
}

export interface QuizReviewLog {
  id: string
  module_title: string
  revision_round: number
  question_stem: string
  passed: boolean
  rejection_reason: string | null
  action_taken: string
  created_at: string
}

export interface QuizReviewSummary {
  quiz_set_id: string
  rejected_count: number
  discarded_count: number
  logs: QuizReviewLog[]
}

export interface WeaknessModule {
  module_id: string | null
  module_title: string
  answered_count: number
  correct_count: number
  accuracy: number
  avg_score: number
  mastery_level: 'untested' | 'weak' | 'moderate' | 'mastered'
  recommended_weight: number
  mastery_score?: number | null
  priority_score?: number
  consecutive_wrong?: number
  recommended_share?: number
  top_missed_points: string[]
}

export interface WeaknessProfile {
  conversation_id: string
  total_answered: number
  recommended_buckets?: Record<string, number>
  modules: WeaknessModule[]
}
