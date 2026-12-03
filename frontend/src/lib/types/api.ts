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

export interface Conversation {
  id: string
  title: string
  created_at: string
  updated_at: string
}

export interface DocumentItem {
  id: string
  conversation_id: string
  filename: string
  char_count: number
  created_at: string
}

export interface KnowledgeModule {
  id: string
  conversation_id: string
  title: string
  summary: string
  source_doc_ids: string[]
  sort_order: number
  created_at: string
}

export interface MessageItem {
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  message_type: 'text' | 'quiz_card'
  quiz_set_id: string | null
  created_at: string
}

export interface QuizSetSummary {
  id: string
  conversation_id: string
  title: string
  total_count: number
  status: 'generating' | 'ready' | 'failed'
  error_message: string | null
  created_at: string
}

export interface ConversationDetail {
  conversation: Conversation
  documents: DocumentItem[]
  total_char_count: number
  modules: KnowledgeModule[]
  messages: MessageItem[]
  quiz_sets: QuizSetSummary[]
}

export interface ChatMessageResponse {
  user_message: MessageItem
  assistant_message: MessageItem
  modules: KnowledgeModule[]
  documents: DocumentItem[]
  quiz_set: QuizSetSummary | null
}

export interface QuestionAttempt {
  id: string
  question_id: string
  user_answer: string | string[] | null
  grading_status: GradingStatus
  verdict: GradingVerdict | null
  score: number | null
  explanation: string | null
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
  sort_order: number
  attempt: QuestionAttempt
}

export interface QuizSetDetail {
  quiz_set: QuizSetSummary
  questions: QuestionDetail[]
}

export interface SubmitAnswerResponse {
  question_id: string
  grading_status: 'queued'
  submitted_at: string
}
