"""JSON response models for the student, admin, and cron routes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, TypeVar

from fastapi import Query
from fastapi_pagination.cursor import CursorPage as BaseCursorPage
from fastapi_pagination.customization import (
    CustomizedPage,
    UseFieldsAliases,
    UseIncludeTotal,
    UseParamsFields,
)
from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

# Cursor page with camelCase JSON (matches the rest of the student API).
TutorCursorPage = CustomizedPage[
    BaseCursorPage[T],
    UseIncludeTotal(False),
    UseParamsFields(size=Query(50, ge=1, le=100, alias="limit")),
    UseFieldsAliases(
        items="messages",
        current_page="currentPage",
        current_page_backwards="currentPageBackwards",
        previous_page="previousPage",
        next_page="nextPage",
    ),
]


class ApiOut(BaseModel):
    model_config = ConfigDict(extra="allow")


class OkOut(ApiOut):
    ok: bool = True


class MessageOut(ApiOut):
    message: str


class OtpStatusOut(ApiOut):
    detail: str
    status: bool


class IdOut(ApiOut):
    id: str


class RegisterUserOut(ApiOut):
    id: str
    email: str | None = None
    firstName: str | None = None
    lastName: str | None = None
    role: str | None = None
    classLevel: str | None = None
    track: str | None = None


class RegisterOut(ApiOut):
    message: str
    user: RegisterUserOut


class SessionUserOut(ApiOut):
    id: str
    email: str | None = None
    firstName: str | None = None
    lastName: str | None = None
    classLevel: str | None = None
    track: str | None = None
    state: str | None = None
    tier: str | None = None
    image: str | None = None
    deviceId: str | None = None
    role: str | None = None
    hasPassword: bool | None = None
    emailVerified: datetime | None = None


class TokenOut(ApiOut):
    accessToken: str
    user: SessionUserOut


class SessionOut(ApiOut):
    user: SessionUserOut


class ProfileUpdateOut(ApiOut):
    message: str
    user: dict


class SettingsProfileOut(ApiOut):
    id: str
    firstName: str | None = None
    lastName: str | None = None
    email: str | None = None
    phone: str | None = None
    state: str | None = None
    classLevel: str | None = None
    track: str | None = None
    image: str | None = None
    tier: str
    tierExpiresAt: str | None = None
    hasPassword: bool
    notificationPreferences: PreferencesOut


class CompleteProfileOut(ApiOut):
    message: str


class PreferencesOut(ApiOut):
    studyReminders: bool
    streakReminders: bool
    announcements: bool


class SubjectCountOut(ApiOut):
    topics: int = 0
    questions: int = 0


class SubjectOut(ApiOut):
    id: str
    name: str
    slug: str
    code: str | None = None
    isWaec: bool | None = None
    isJamb: bool | None = None
    isNeco: bool | None = None
    isActive: bool | None = None
    trackCategory: str | None = None
    count: SubjectCountOut | None = Field(default=None, alias="_count")


class SubjectsOut(ApiOut):
    subjects: list[SubjectOut]


class CurriculumTopicOut(ApiOut):
    id: str
    title: str
    slug: str
    orderIndex: int
    estimatedMinutes: int
    waecWeight: float
    jambWeight: float


class CurriculumLevelOut(ApiOut):
    classLevel: str
    term: str
    topics: list[CurriculumTopicOut]


class SubjectCurriculumOut(ApiOut):
    subject: SubjectOut
    levels: list[CurriculumLevelOut]


class AdminCurriculumOut(ApiOut):
    id: str
    subjectId: str
    classLevel: str
    term: str


class AdminCurriculumsOut(ApiOut):
    curriculums: list[AdminCurriculumOut]


class AdminTopicOut(ApiOut):
    id: str
    subjectId: str
    curriculumLevelId: str | None = None
    title: str
    slug: str
    orderIndex: int
    estimatedMinutes: int
    waecWeight: float
    jambWeight: float


class AdminTopicsOut(ApiOut):
    topics: list[AdminTopicOut]


class TopicSummaryOut(ApiOut):
    subjectId: str
    subjectName: str
    topicId: str
    topicTitle: str
    questionCount: int


class QuestionOut(ApiOut):
    id: str
    subjectId: str | None = None
    topicId: str | None = None
    examType: str | None = None
    examYear: int | None = None
    questionNumber: int | None = None
    questionText: str
    questionType: str | None = None
    options: dict | list | None = None
    difficulty: str | None = None
    marks: int | None = None


class ExplanationOut(ApiOut):
    questionId: str
    explanation: str
    simplifiedExplanation: str | None = None
    commonMistakes: list[dict] = []
    solutionImageUrl: str | None = None
    needsReview: bool = False
    source: str


class QuestionPageOut(ApiOut):
    questions: list[QuestionOut]
    pagination: dict


class TopicQuizQuestionsOut(ApiOut):
    questions: list[QuestionOut]
    # The exam the questions came from: the requested one, or the fallback.
    examType: str | None = None
    requestedExamType: str


class QuizOut(ApiOut):
    assessmentId: str
    attemptId: str
    title: str
    source: str
    totalQuestions: int
    timeLimitMinutes: int | None = None
    questions: list[QuestionOut]
    resumed: bool | None = None
    deadlineAt: str | None = None
    # Past papers only: the provider cursor for the paper's next page.
    nextCursor: str | None = None


class PastPaperPageOut(ApiOut):
    questions: list[QuestionOut]
    nextCursor: str | None = None
    timeLimitMinutes: int | None = None
    deadlineAt: str | None = None


class PastPaperAttemptOut(ApiOut):
    attemptId: str
    completedAt: str
    percentage: float | None = None
    score: float | None = None
    totalMarks: float | None = None


class PastPaperYearHistoryOut(ApiOut):
    year: int
    # Oldest first, so the list reads as a progression.
    attempts: list[PastPaperAttemptOut]


class PastPaperHistoryOut(ApiOut):
    years: list[PastPaperYearHistoryOut]


class AttemptResultOut(ApiOut):
    attemptId: str
    assessmentTitle: str | None = None
    assessmentType: str | None = None
    examYear: int | None = None
    score: float | None = None
    totalMarks: float | None = None
    percentage: float | None = None
    grade: str | None = None
    gradeRemark: str | None = None
    isCredit: bool | None = None
    totalQuestions: int | None = None
    correctCount: int | None = None
    results: list[dict] = []
    topicBreakdown: list[dict] = []


class BoardOut(ApiOut):
    board: str
    ready: bool
    qualifying: int
    started: int
    required: int
    reason: str | None = None


class BoardsOut(ApiOut):
    boards: dict[str, BoardOut]


class MockOptionsOut(ApiOut):
    examType: str | None = None
    subjects: list[dict]


class JambSpecOut(ApiOut):
    englishQuestions: int
    subjectQuestions: int
    totalQuestions: int
    durationMinutes: int
    totalMarks: int


class JambSubjectOut(ApiOut):
    id: str
    name: str
    slug: str
    code: str | None = None
    # The key the provider is asked by (our slug) and the subject's category.
    providerKey: str
    category: str | None = None
    # Questions this subject contributes to a sitting.
    questions: int


class JambOptionsOut(ApiOut):
    spec: JambSpecOut
    english: JambSubjectOut | None = None
    subjects: list[JambSubjectOut]


class JambCoverageOut(ApiOut):
    subjectId: str
    subjectName: str
    code: str | None = None
    required: int
    available: int


class JambPrepareOut(ApiOut):
    outcome: str
    examYear: int
    ready: bool
    message: str
    coverage: list[JambCoverageOut] = []


class DeckRefOut(ApiOut):
    id: str
    title: str
    source: str | None = None


class DecksOut(ApiOut):
    decks: list[dict]


class DeckCreatedOut(ApiOut):
    deck: DeckRefOut


class ActivityPointOut(ApiOut):
    date: str
    reviews: int
    successful: int


class DeckStatOut(ApiOut):
    deckId: str
    title: str
    total: int
    due: int
    fresh: int
    reviewed: int
    retention: float | None


class DifficultyMixOut(ApiOut):
    easy: int
    medium: int
    hard: int


class LeechCardOut(ApiOut):
    cardId: str
    prompt: str
    deckTitle: str
    lapses: int
    reviews: int
    successRate: int


class FlashcardStatsBody(ApiOut):
    reviewsThisWeek: int
    cardsLearned: int
    measuredRetention: float | None
    predictedRetention: float | None
    streak: int
    activity: list[ActivityPointOut]
    decks: list[DeckStatOut]
    difficultyMix: DifficultyMixOut
    leechCards: list[LeechCardOut]
    totalDue: int
    totalNew: int


class FlashcardStatsOut(ApiOut):
    stats: FlashcardStatsBody


class RecommendationsOut(ApiOut):
    recommendations: list[dict]


class PreviewOut(ApiOut):
    lessonId: str
    title: str
    cards: list[dict]
    cardCount: int


class GeneratedDeckOut(ApiOut):
    deck: DeckRefOut
    counts: dict
    cardCount: int


class ReviewOut(ApiOut):
    outcome: str
    review: dict
    topicId: str | None = None


class EnrollOut(ApiOut):
    deckId: str
    enrolled: bool


class DeletedDeckOut(ApiOut):
    deckId: str


class StudyQueueOut(ApiOut):
    deck: DeckRefOut
    queue: list[dict]
    dueCount: int
    newCount: int


class PlanPageOut(ApiOut):
    today: str
    classLevel: str | None = None
    termLabel: str | None = None
    termSource: str | None = None
    currentTerm: str | None = None
    daysToExam: int | None = None
    defaults: dict | None = None
    subjects: list[dict] = []
    plan: dict | None = None


class PlanCreatedOut(ApiOut):
    planId: str


class PlanIssueOut(ApiOut):
    code: str
    message: str
    day: int | None = None
    subjectId: str | None = None


class PlanPreviewOut(ApiOut):
    valid: bool
    errors: list[PlanIssueOut] = []
    warnings: list[PlanIssueOut] = []
    summary: dict | None = None
    window: dict | None = None


class ItemStatusOut(ApiOut):
    status: str


class RecordedOut(ApiOut):
    recorded: int


class ProgressOut(ApiOut):
    progress: dict


class LibraryOut(ApiOut):
    # `subjects` is the shelf (no subjectId); `resources` is one subject's list.
    subjects: list[dict] | None = None
    resources: list[dict] | None = None


class AchievementsOut(ApiOut):
    achievements: list[dict]
    earned: int


class AwardOut(ApiOut):
    checked: bool
    newlyEarned: list[str]
    count: int


class AvatarOut(ApiOut):
    message: str
    image: str


class PapersOut(ApiOut):
    papers: list[dict]


class CoverageOut(ApiOut):
    provider: str
    summary: dict
    examBodies: list[dict]


class DiscoveryOut(ApiOut):
    provider: str
    data: dict | list[dict]


class CatalogueSubjectOut(ApiOut):
    slug: str
    name: str
    displayName: str
    category: str
    examTypes: list[str]


class CatalogueSubjectsOut(ApiOut):
    provider: str
    data: list[CatalogueSubjectOut]


class CatalogueYearOut(ApiOut):
    year: int
    # None when only the provider lists the paper and nothing is stored yet.
    questionCount: int | None
    cached: bool


class CatalogueSubjectRefOut(ApiOut):
    slug: str
    name: str


class CatalogueYearsOut(ApiOut):
    provider: str
    subject: CatalogueSubjectRefOut
    exam: str
    # False when discovery is still running or ran out of time: the list is
    # what is known so far, and asking again later may add years.
    complete: bool
    data: list[CatalogueYearOut]


class PretestOut(ApiOut):
    passed: bool | None = None
    alreadyPassed: bool | None = None
    percentage: float | None = None
    correctCount: int | None = None
    totalQuestions: int | None = None
    threshold: int | None = None
    assessmentId: str | None = None
    attemptId: str | None = None
    title: str | None = None
    questions: list[QuestionOut] | None = None


class AnnouncementsOut(ApiOut):
    announcements: list[dict]


class NotificationItemOut(ApiOut):
    id: str
    type: str
    title: str
    body: str
    url: str | None = None
    readAt: str | None = None
    createdAt: str | None = None


class NotificationsOut(ApiOut):
    notifications: list[NotificationItemOut]
    nextCursor: str | None = None


class UnreadCountOut(ApiOut):
    count: int


class DashboardOut(ApiOut):
    firstName: str | None = None
    streak: int
    tier: str
    session: dict | None = None
    subjects: dict[str, dict] = {}
    todayItems: list[dict] = []
    hasStudyPlan: bool = False
    hasActivity: bool = False
    recentAttempts: list[dict] = []
    attemptTotal: int = 0
    bestScore: float | None = None
    lastWeekActivity: int = 0
    totalResponses: int = 0
    correctResponses: int = 0
    accuracy: int | None = None
    topicCount: int = 0
    achievements: dict


class PerformanceOut(ApiOut):
    attempts: list[dict]
    attemptTotal: int = 0
    subjects: list[dict]
    advanced: bool
    subject: dict | None = None


class TopicStandingsOut(ApiOut):
    topics: list[dict]
    status: str = "all"


class ClassroomSubjectsOut(ApiOut):
    subjects: list[dict]


class SubjectPageOut(ApiOut):
    subject: dict
    topics: list[dict]


class TopicPageOut(ApiOut):
    subject: dict
    topic: dict
    colour: str
    mastery: float | int
    available: bool
    alreadyPassed: bool
    attemptedCount: int
    level: str | None = None
    retention: float | None = None
    confidence: float | None = None
    accObservations: int = 0
    lessonObservations: int = 0
    srsObservations: int = 0
    prerequisites: list[dict] = []
    deckId: str | None = None
    canonicalLessonId: str | None = None
    createsAttempt: bool | None = None
    lesson: dict | None = None


class PracticeResultOut(ApiOut):
    result: dict | None = None


class CheckoutOut(ApiOut):
    authorizationUrl: str


class WebhookOut(ApiOut):
    received: bool
    duplicate: bool | None = None
    outcome: str | None = None


class AdminRowOut(ApiOut):
    id: str
    email: str | None = None
    username: str | None = None
    isOwner: bool
    isActive: bool
    lastLoginAt: str | None = None


class AdminTokenOut(ApiOut):
    accessToken: str
    admin: AdminRowOut


class AdminCreatedOut(ApiOut):
    admin: AdminRowOut


class AdminSessionOut(ApiOut):
    admin: dict


class AdminsOut(ApiOut):
    admins: list[AdminRowOut]


class StudentsPageOut(ApiOut):
    students: list[dict]
    pagination: dict | None = None


class StudentDetailOut(ApiOut):
    id: str
    email: str | None = None
    phone: str | None = None
    firstName: str | None = None
    lastName: str | None = None
    classLevel: str | None = None
    track: str | None = None
    tier: str | None = None


class AdminQuestionsOut(ApiOut):
    questions: list[dict]
    pagination: dict


class UsageOut(ApiOut):
    responseCount: int
    assessmentCount: int
    deletable: bool


class QuestionCoverageOut(ApiOut):
    subjects: list[dict]


class DeleteQuestionsOut(ApiOut):
    deleted: list[str]
    refused: list
    notFound: list[str]


class ImportQuestionsOut(ApiOut):
    message: str
    imported: int
    skipped: int
    errors: list


class LessonTopicOut(ApiOut):
    topicTitle: str
    lesson: dict | None = None


class LessonImportOut(ApiOut):
    message: str
    lessonId: str
    blockCount: int
    warnings: list


class LessonTreeOut(ApiOut):
    subjects: list[dict]


class MaterialOut(ApiOut):
    id: str
    subjectId: str
    title: str
    description: str | None = None
    resourceType: str
    url: str | None = None


class SignUploadOut(ApiOut):
    cloudName: str | None = None
    apiKey: str | None = None
    timestamp: int
    signature: str
    folder: str
    deliveryType: str | None = None
    allowedFormats: list[str] | None = None


class TermOut(ApiOut):
    id: str
    session: str
    term: str
    startsOn: str
    endsOn: str


class AnnouncementOut(ApiOut):
    id: str
    title: str
    body: str
    url: str | None = None
    audience: dict | None = None
    status: str | None = None


class AnnouncementCreatedOut(ApiOut):
    id: str
    recipientCount: int


class AudiencePreviewOut(ApiOut):
    students: int
    subscribedStudents: int
    devices: int


class AnnouncementTestOut(ApiOut):
    devices: int
    sent: int
    student: str | None = None


class AuditOut(ApiOut):
    entries: list[dict]
    pagination: dict | None = None


class StatsOut(ApiOut):
    students: int
    questions: int
    attempts: int


class OverviewOut(ApiOut):
    total: int
    subjectCount: int
    topicCount: int
    unlinkedCount: int
    subjects: list[dict]
    byExam: list[dict]
    byDifficulty: list[dict]
    examYears: list[int]


class FormOptionsOut(ApiOut):
    subjects: list[dict]
    topics: list[dict]


class LessonBrowseOut(ApiOut):
    subjects: list[dict]
    rows: list[dict]
    levels: list[dict]


class MaterialSubjectsOut(ApiOut):
    subjects: list[dict]


class AuditActorsOut(ApiOut):
    actors: list[dict]


class DeletionImpactOut(ApiOut):
    impact: dict


class BackfillOut(ApiOut):
    ledger: dict
    wasReset: bool
    blockCleared: bool


class CronDrainOut(ApiOut):
    claimed: int
    sent: int
    failed: int
    gone: int
    retrying: int


class CronReminderOut(ApiOut):
    processed: int
    notified: int
    inbox: int = 0
    sent: int
    skipped: int
    done: bool


class AnalyticsOut(ApiOut):
    users: dict
    signupsByMonth: list[dict]
    learners: dict
    learnersByMonth: list[dict]
    assessments: dict
    assessmentsByMonth: list[dict]
    subscriptions: list[dict]
    classLevels: list[dict]
    states: list[dict]
    funnel: dict


class CalibrationOut(ApiOut):
    overall: dict
    buckets: list[dict]
    byEvidence: dict
    byDifficulty: dict


class TutorMessageOut(ApiOut):
    id: str
    role: str
    content: str
    groundedOn: list = Field(default_factory=list)
    a2ui: list = Field(default_factory=list)
    tools: list = Field(default_factory=list)
    createdAt: str | None = None


class TutorActiveRunOut(ApiOut):
    runId: str
    status: Literal["running", "paused"]


class TutorThreadOut(ApiOut):
    id: str
    title: str | None = None
    subjectId: str | None = None
    topicId: str | None = None
    questionId: str | None = None
    lessonId: str | None = None
    examType: str | None = None
    examYear: int | None = None
    archived: bool = False
    activeRun: TutorActiveRunOut | None = None
    createdAt: str | None = None
    updatedAt: str | None = None
    messages: list[TutorMessageOut] | None = None
    assistantMessage: TutorMessageOut | None = None


class TutorMemoryOut(ApiOut):
    id: str
    kind: str
    text: str
    expiresAt: datetime
    lastUsedAt: datetime | None = None
    createdAt: datetime | None = None


class TutorMemoriesOut(ApiOut):
    memories: list[TutorMemoryOut]


class TutorThreadsOut(ApiOut):
    threads: list[TutorThreadOut]


class TutorPostMessageOut(ApiOut):
    userMessage: TutorMessageOut
    assistantMessage: TutorMessageOut


TutorMessagesOut = TutorCursorPage[TutorMessageOut]


class TutorStreamStopOut(ApiOut):
    ok: bool = True
    cancelled: bool = True
    streamId: str | None = None


class TutorActionProposalOut(ApiOut):
    actionId: str
    checkpointId: str | None = None
    tool: str
    args: dict = Field(default_factory=dict)
    summary: str
    destructive: bool = False
    fields: list | None = None


class TutorActionResumeOut(ApiOut):
    ok: bool = True
    approved: bool
    assistantMessage: TutorMessageOut | None = None
    proposalMessage: TutorMessageOut | None = None
    actionResult: dict | None = None


class AdminAstraThreadOut(ApiOut):
    id: str
    title: str | None = None
    archived: bool = False
    activeRun: TutorActiveRunOut | None = None
    createdAt: str | None = None
    updatedAt: str | None = None
    messages: list[TutorMessageOut] | None = None
    assistantMessage: TutorMessageOut | None = None


class AdminAstraThreadsOut(ApiOut):
    threads: list[AdminAstraThreadOut]


class CenterAstraThreadOut(ApiOut):
    id: str
    centerId: str | None = None
    title: str | None = None
    archived: bool = False
    activeRun: TutorActiveRunOut | None = None
    createdAt: str | None = None
    updatedAt: str | None = None
    messages: list[TutorMessageOut] | None = None
    assistantMessage: TutorMessageOut | None = None


class CenterAstraThreadsOut(ApiOut):
    threads: list[CenterAstraThreadOut]


class RagJobOut(ApiOut):
    id: str
    source: str
    entityId: str | None = None
    status: str
    chunks: int = 0
    error: str | None = None
    createdAt: str | None = None
    finishedAt: str | None = None


class RagJobsOut(ApiOut):
    jobs: list[RagJobOut]


class RagReindexOut(ApiOut):
    ok: bool
    chunks: int = 0
    jobId: str | None = None
    error: str | None = None


class TutorCheckpointOut(ApiOut):
    checkpointId: str | None = None
    next: list = Field(default_factory=list)
    createdAt: object | None = None
    metadata: dict = Field(default_factory=dict)
    values: dict = Field(default_factory=dict)


class TutorCheckpointHistoryOut(ApiOut):
    checkpoints: list[TutorCheckpointOut]


class TutorTimeTravelOut(ApiOut):
    ok: bool = True
    checkpointId: str | None = None
    forkedFrom: str | None = None
    route: str | None = None
    question: str | None = None


class XpProfileOut(ApiOut):
    totalXp: int
    level: int
    title: str
    xpIntoLevel: int
    xpToNext: int
    levelSpan: int
    isMax: bool
    recent: list[dict]


class DailyQuestsOut(ApiOut):
    day: str
    quests: list[dict]
    allComplete: bool
    bonusXp: int
    bonusAwarded: bool


class StreakOut(ApiOut):
    timezone: str
    today: str
    currentStreak: int
    longestStreak: int
    days: list[str]
    studiedToday: bool
    daysSinceLastStudy: int | None


class ImprovementOut(ApiOut):
    status: str
    message: str | None = None
