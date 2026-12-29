from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, EmailStr, Field, model_validator

from app.domain import PHONE_PATTERN, ClassLevel, NigerianState, Term, Track


def upper_enum(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


# Postgres enum labels are uppercase; accept any casing from clients.
Caps = BeforeValidator(upper_enum)

ExamType = Annotated[Literal["WAEC", "JAMB", "NECO", "CUSTOM"], Caps]
Board = Annotated[Literal["WAEC", "JAMB", "NECO"], Caps]
Difficulty = Annotated[Literal["BASIC", "INTERMEDIATE", "ADVANCED"], Caps]
QuestionType = Annotated[Literal["OBJECTIVE", "THEORY", "FILL_IN_BLANK"], Caps]
Tier = Annotated[Literal["FREEMIUM", "STANDARD", "PREMIUM"], Caps]
BillingPeriod = Annotated[Literal["MONTHLY", "YEARLY"], Caps]
ReviewRating = Annotated[Literal["AGAIN", "HARD", "GOOD", "EASY"], Caps]
PlanItemStatus = Annotated[Literal["COMPLETED", "SKIPPED", "PENDING"], Caps]
ProgressStatus = Annotated[Literal["NOT_STARTED", "IN_PROGRESS", "COMPLETED"], Caps]
MaterialType = Annotated[Literal["PDF", "IMAGE", "VIDEO", "LINK"], Caps]
ClassLevelIn = Annotated[ClassLevel, Caps]
TrackIn = Annotated[Track, Caps]
TrackCategory = Annotated[
    Literal["CORE", "SCIENCE", "ARTS", "COMMERCIAL", "VOCATIONAL"], Caps
]
type Weekday = Literal[1, 2, 3, 4, 5, 6, 7]
type Phone = Annotated[str, Field(pattern=PHONE_PATTERN)]


class RegisterIn(BaseModel):
    # TEACHER is intentionally omitted — reserved for a future School portal.
    role: Literal["STUDENT", "TUTOR"] = "STUDENT"
    firstName: str = Field(min_length=2, max_length=50)
    lastName: str = Field(min_length=2, max_length=50)
    email: EmailStr
    password: str = Field(min_length=6, max_length=25)
    classLevel: ClassLevel | None = None
    track: Track | None = None
    state: NigerianState

    @model_validator(mode="after")
    def student_profile_required(self) -> "RegisterIn":
        if self.role == "STUDENT" and (self.classLevel is None or self.track is None):
            raise ValueError("classLevel and track are required for students")
        return self


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1)
    deviceLabel: str | None = None


class ProfilePatch(BaseModel):
    firstName: str | None = Field(default=None, min_length=2, max_length=50)
    lastName: str | None = Field(default=None, min_length=2, max_length=50)
    phone: Phone | Literal[""] | None = None
    state: NigerianState | Literal[""] | None = None
    classLevel: ClassLevel | None = None
    track: Track | None = None


class CompleteProfileIn(BaseModel):
    classLevel: ClassLevel
    track: Track
    state: NigerianState


class PasswordIn(BaseModel):
    currentPassword: str = Field(min_length=1)
    newPassword: str = Field(min_length=6, max_length=25)


class DeleteAccountIn(BaseModel):
    """Identity check for self-service deletion.

    Password accounts send ``password``; Google-only accounts (no password) send
    ``confirmEmail`` instead.
    """

    password: str | None = None
    confirmEmail: str | None = None


class ForgotPasswordIn(BaseModel):
    email: EmailStr


class ResetPasswordIn(BaseModel):
    email: EmailStr
    token: str
    newPassword: str = Field(min_length=6, max_length=25)


class AdminForgotPasswordIn(BaseModel):
    identifier: str = Field(min_length=3)


class AdminResetPasswordIn(BaseModel):
    identifier: str = Field(min_length=3)
    token: str
    newPassword: str = Field(min_length=6)


class OTPRequestIn(BaseModel):
    email: EmailStr


class OTPVerifyIn(BaseModel):
    email: EmailStr
    otp: str = Field(min_length=4, max_length=10)


class GoogleTokensIn(BaseModel):
    code: str
    redirectUri: str | None = None
    deviceLabel: str | None = None


class DeviceIn(BaseModel):
    deviceId: str | None = None
    allOthers: bool | None = None

    @model_validator(mode="after")
    def one_of(self):
        if bool(self.deviceId) == bool(self.allOthers):
            raise ValueError("Send deviceId or allOthers")
        return self


class PreferencePatch(BaseModel):
    studyReminders: bool | None = None
    streakReminders: bool | None = None
    announcements: bool | None = None

    @model_validator(mode="after")
    def one_field(self):
        if (
            self.studyReminders is None
            and self.streakReminders is None
            and self.announcements is None
        ):
            raise ValueError("Send at least one preference")
        return self


class GenerateQuizIn(BaseModel):
    subjectId: str | None = None
    subjectSlug: str | None = None
    topicIds: list[str] | None = None
    topicSlug: str | None = None
    difficulty: Difficulty | None = None
    examType: ExamType | None = None
    examYear: int | None = Field(default=None, ge=2001, le=2100)
    title: str | None = None
    count: int = Field(default=10, ge=5, le=60)
    untimed: bool = False
    # Start the graded exit that completes a lesson. The server then picks the
    # count, timing and pass mark itself from the lesson; the fields above that
    # would otherwise shape the quiz are ignored.
    practiceExit: bool = False

    @model_validator(mode="after")
    def subject_present(self):
        if not self.subjectId and not self.subjectSlug:
            raise ValueError("subjectId or subjectSlug is required")
        return self


class AnswerIn(BaseModel):
    questionId: str
    selectedAnswer: str | None = None
    timeSpentSeconds: int = Field(default=0, ge=0, le=86400)
    flaggedForReview: bool | None = None


class PracticeExitIn(BaseModel):
    subjectSlug: str | None = None
    topicSlug: str | None = None


class PastPaperIn(BaseModel):
    # The provider's subject key, as listed by /api/questions/coverage/subjects.
    subject: str = Field(min_length=1, max_length=80)
    # Lower-case provider exam key: jamb, waec or neco.
    examType: str = Field(min_length=1, max_length=20)
    examYear: int = Field(ge=1980, le=2100)


class PastPaperMoreIn(BaseModel):
    subject: str = Field(min_length=1, max_length=80)
    cursor: str = Field(min_length=1, max_length=2000)


class SubmitIn(BaseModel):
    attemptId: str
    answers: list[AnswerIn] = Field(default_factory=list, max_length=200)
    awayEvents: int | None = Field(default=None, ge=0, le=10000)
    practiceExit: PracticeExitIn | None = None

    @model_validator(mode="after")
    def unique_questions(self):
        ids = [answer.questionId for answer in self.answers]
        if len(ids) != len(set(ids)):
            raise ValueError("Each question can be answered once")
        return self


class ScopePoint(BaseModel):
    classLevel: ClassLevel
    term: Term


class ScopedMockIn(BaseModel):
    # Omitted for a mock drawn from every board.
    examType: Board | None = None
    subjectId: str
    from_: ScopePoint = Field(alias="from")
    to: ScopePoint
    count: int = Field(default=40, ge=5, le=80)
    # Omitted for the default, an untimed sitting; otherwise the student's own
    # clock, up to half an hour.
    timeLimitMinutes: int | None = Field(default=None, ge=5, le=30)

    model_config = {"populate_by_name": True}


class JambIn(BaseModel):
    subjectIds: list[str] = Field(min_length=3, max_length=3)
    examYear: int = Field(ge=1978, le=2100)


class AllocationIn(BaseModel):
    """A subject the student wants on a weekday. `minutes` is a multiple of 30."""

    day: Weekday = Field(description="ISO weekday: 1 is Monday, 7 is Sunday.")
    subjectId: str = Field(min_length=1, description="A subject id from the plan.")
    minutes: int | None = Field(
        default=None,
        ge=30,
        le=600,
        description=(
            "Minutes for this subject that day, in steps of 30. Omit for one session."
        ),
    )
    strength: Annotated[Literal["PREFERRED", "PINNED"], Caps] = Field(
        default="PREFERRED",
        description=(
            "PREFERRED can move if nothing is ready to study. "
            "PINNED keeps the slot for this subject."
        ),
    )


class DayMinutesIn(BaseModel):
    """Minutes for one study day, overriding the weekday/weekend default."""

    day: Weekday = Field(description="ISO weekday: 1 is Monday, 7 is Sunday.")
    minutes: int = Field(ge=30, le=600, description="Study minutes on that day.")


class TimetableIn(BaseModel):
    version: Literal[1] = 1
    mode: Annotated[Literal["SMART", "CUSTOM"], Caps] = Field(
        default="SMART",
        description=(
            "SMART: the planner picks subjects each day. "
            "CUSTOM: the student puts subjects on days (allocations)."
        ),
    )
    dayMinutes: list[DayMinutesIn] = Field(
        default_factory=list,
        max_length=7,
        description="Study minutes for single days that differ from the usual.",
    )
    allocations: list[AllocationIn] = Field(
        default_factory=list,
        max_length=60,
        description="Subjects on weekdays. Only used when mode is CUSTOM.",
    )


class StudyPlanIn(BaseModel):
    classLevel: ClassLevel
    term: Term
    subjectIds: list[str] = Field(min_length=1, max_length=20)
    studyDays: list[Weekday] = Field(min_length=1, max_length=7)
    weekdayMinutes: int = Field(ge=0, le=480)
    weekendMinutes: int = Field(ge=0, le=600)
    targetExam: ExamType | None = None
    targetDate: date | None = None
    forceExamMode: bool = False
    # Omitted keeps the plan's timetable; an explicit null returns it to Smart.
    timetable: TimetableIn | None = None

    @model_validator(mode="after")
    def exam_pair(self):
        if bool(self.targetExam) != bool(self.targetDate):
            raise ValueError("An exam target needs both an exam and a date")
        return self


class CheckoutIn(BaseModel):
    tier: Tier
    period: BillingPeriod


class PushKeysIn(BaseModel):
    p256dh: str = Field(min_length=1)
    auth: str = Field(min_length=1)


class PushIn(BaseModel):
    endpoint: str
    keys: PushKeysIn


class DeckIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    subjectId: str | None = None


class LessonRef(BaseModel):
    lessonId: str


class EnrollIn(BaseModel):
    enrolled: bool


class ItemStatusIn(BaseModel):
    status: PlanItemStatus


class PositionIn(BaseModel):
    subjectId: str
    topicId: str | None = None


class PositionsIn(BaseModel):
    positions: list[PositionIn] = Field(max_length=20)


class ProgressIn(BaseModel):
    status: ProgressStatus | None = None
    completionPercent: int | None = Field(default=None, ge=0, le=100)
    checkpointData: dict | None = None
    masteryScore: int | None = None
    timeSpentMinutes: int | None = None


class EndpointIn(BaseModel):
    endpoint: str


class AdminCreateIn(BaseModel):
    identifier: str = Field(min_length=3)
    password: str = Field(min_length=12)


class ActiveIn(BaseModel):
    isActive: bool


class ReviewIn(BaseModel):
    flashcardId: str
    rating: ReviewRating
    responseTimeMs: int | None = None
    objectiveCorrect: bool | None = None


class PretestAnswerIn(BaseModel):
    questionId: str
    selectedAnswer: str | None = None
    timeSpentSeconds: int | None = None


class PretestIn(BaseModel):
    attemptId: str | None = None
    answers: list[PretestAnswerIn] | None = None


class StudentProfileIn(BaseModel):
    firstName: str
    lastName: str
    email: str | None = None
    phone: str | None = None
    classLevel: ClassLevel | None = None
    track: Track | None = None
    state: NigerianState | None = None


class StudentStatusIn(BaseModel):
    isActive: bool
    reason: str | None = None


class StudentTierIn(BaseModel):
    tier: Tier
    period: BillingPeriod = "MONTHLY"
    note: str | None = None


class QuestionCreateIn(BaseModel):
    subjectId: str
    topicId: str | None = None
    examType: ExamType
    examYear: int | None = None
    questionNumber: int | None = None
    questionText: str
    questionImageUrl: str | None = None
    questionType: QuestionType = "OBJECTIVE"
    options: dict | None = None
    correctAnswer: str
    explanation: str
    explanationImageUrl: str | None = None
    difficulty: Difficulty = "INTERMEDIATE"
    marks: int = 1
    timeEstimateSeconds: int = 90


class QuestionPatchIn(BaseModel):
    subjectId: str | None = None
    topicId: str | None = None
    examType: ExamType | None = None
    examYear: int | None = None
    questionNumber: int | None = None
    questionText: str | None = None
    questionImageUrl: str | None = None
    questionType: QuestionType | None = None
    options: dict | None = None
    correctAnswer: str | None = None
    explanation: str | None = None
    explanationImageUrl: str | None = None
    difficulty: Difficulty | None = None
    marks: int | None = None
    timeEstimateSeconds: int | None = None


class ImportQuestionIn(BaseModel):
    subjectCode: str | None = None
    topicSlug: str | None = None
    examType: str | None = None
    examYear: int | None = None
    questionNumber: int | None = None
    questionText: str | None = None
    questionType: str | None = None
    options: dict | None = None
    correctAnswer: str | None = None
    explanation: str | None = None
    difficulty: str | None = None
    marks: int | None = None
    timeEstimateSeconds: int | None = None


class ImportQuestionsIn(BaseModel):
    questions: list[ImportQuestionIn] | None = None
    skipDuplicates: bool = True


class CoverageImportQuestionIn(BaseModel):
    questionNumber: int | None = None
    subjectCode: str | None = None
    topicSlug: str | None = None
    examType: str | None = None
    examYear: int | None = None
    country: str | None = None
    questionType: str | None = None
    hasPassage: bool = False
    passage: str | None = None
    questionText: str | None = None
    questionImage: str | None = None
    options: dict | None = None
    correctAnswer: str | None = None
    explanation: str | None = None
    detailedExplanation: str | None = None
    possibleMistakes: list[str] | None = None
    solutionImage: str | None = None
    difficulty: str | None = None
    marks: int | None = None


class ImportCoverageQuestionsIn(BaseModel):
    questions: list[CoverageImportQuestionIn] | None = None
    skipDuplicates: bool = True


class DeleteQuestionsIn(BaseModel):
    ids: list[str] = Field(default_factory=list)


class SignMaterialIn(BaseModel):
    type: Literal["PDF", "IMAGE"]


class MaterialCreateIn(BaseModel):
    subjectId: str
    title: str
    description: str | None = None
    resourceType: MaterialType
    url: str
    author: str | None = None
    isFree: bool = True


class MaterialPatchIn(BaseModel):
    title: str | None = None
    description: str | None = None
    resourceType: MaterialType | None = None
    url: str | None = None
    author: str | None = None
    isFree: bool | None = None


class LessonImportIn(BaseModel):
    topicId: str | None = None
    markdown: str | None = None
    confirm: bool | None = None


class AudienceIn(BaseModel):
    model_config = {"extra": "allow"}

    examTargets: list[ExamType] | None = None
    classLevels: list[ClassLevel] | None = None
    tracks: list[Track] | None = None
    tiers: list[Tier] | None = None
    userIds: list[str] | None = None


class AnnouncementCreateIn(BaseModel):
    title: str | None = None
    body: str | None = None
    url: str | None = None
    audience: AudienceIn | None = None
    expiresInDays: int = 7


class AnnouncementPreviewIn(BaseModel):
    audience: AudienceIn | None = None


class AnnouncementTestIn(BaseModel):
    title: str | None = None
    body: str | None = None
    url: str | None = None
    contact: str | None = None


class AcademicTermIn(BaseModel):
    session: str
    term: Term
    startsOn: str
    endsOn: str


class SubjectCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    code: str = Field(min_length=2, max_length=16)
    trackCategory: TrackCategory
    isWaec: bool = False
    isJamb: bool = False
    isNeco: bool = False
    isActive: bool = True


class SubjectPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    code: str | None = Field(default=None, min_length=2, max_length=16)
    trackCategory: TrackCategory | None = None
    isWaec: bool | None = None
    isJamb: bool | None = None
    isNeco: bool | None = None
    isActive: bool | None = None


class CurriculumCreateIn(BaseModel):
    subjectId: str = Field(min_length=1)
    classLevel: ClassLevelIn
    term: Term


class CurriculumPatchIn(BaseModel):
    classLevel: ClassLevelIn | None = None
    term: Term | None = None


class TopicCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    orderIndex: int | None = Field(default=None, ge=0)
    estimatedMinutes: int = Field(default=45, ge=1, le=600)
    waecWeight: float = Field(default=0.0, ge=0, le=1)
    jambWeight: float = Field(default=0.0, ge=0, le=1)


class TopicPatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    curriculumLevelId: str | None = None
    orderIndex: int | None = Field(default=None, ge=0)
    estimatedMinutes: int | None = Field(default=None, ge=1, le=600)
    waecWeight: float | None = Field(default=None, ge=0, le=1)
    jambWeight: float | None = Field(default=None, ge=0, le=1)


class ProviderBackfillIn(BaseModel):
    subjectSlug: str
    examType: Board
    examYear: int
    reset: bool = False
    clearBlock: bool = False


class TopicAnswerIn(BaseModel):
    questionId: str = Field(min_length=1, max_length=64)
    # Graded here against the stored answer. Practice settles a question only
    # once it is right, so it sends `firstTry` instead.
    selectedAnswer: str | None = Field(default=None, max_length=8)
    firstTry: bool | None = None
    seconds: float | None = Field(default=None, ge=0, le=3600)


class TopicAnswersIn(BaseModel):
    subjectId: str = Field(min_length=1, max_length=64)
    topic: str = Field(min_length=1, max_length=64)
    answers: list[TopicAnswerIn] = Field(min_length=1, max_length=50)


class AstraPageEntityIn(BaseModel):
    """A record the person has open. The server checks they may see it."""

    type: str = Field(min_length=1, max_length=24)
    id: str = Field(min_length=1, max_length=64)


class AstraPageIn(BaseModel):
    """The page a message was sent from."""

    page: str | None = Field(default=None, max_length=40)
    entity: AstraPageEntityIn | None = None


class TutorThreadCreateIn(BaseModel):
    context: AstraPageIn | None = None
    subjectId: str | None = None
    topicId: str | None = None
    questionId: str | None = None
    lessonId: str | None = None
    title: str | None = Field(default=None, max_length=120)
    firstMessage: str | None = Field(default=None, max_length=8000)
    wrongAnswerContext: str | None = Field(default=None, max_length=500)


class TutorMessageIn(BaseModel):
    context: AstraPageIn | None = None
    content: str = Field(min_length=1, max_length=8000)


class TutorStreamStopIn(BaseModel):
    """Optional stream id from the ``streamStarted`` SSE event."""

    streamId: str | None = Field(default=None, min_length=1)


class TutorActionResumeIn(BaseModel):
    """Approve or reject a paused tutor action. Does not send a new chat message."""

    approved: bool
    actionId: str | None = Field(default=None, min_length=1)
    args: dict | None = None
    stream: bool = False


class TutorUiEventIn(BaseModel):
    """A student action inside a chat surface. The server decides what it means."""

    event: Literal["quiz_answer"]
    quizId: str = Field(min_length=1, max_length=64)
    questionIndex: int = Field(ge=0, le=20)
    choiceIndex: int = Field(ge=0, le=10)


class TutorFeedbackIn(BaseModel):
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=1000)


class RagReindexIn(BaseModel):
    subjectId: str | None = None
    source: Literal["lesson", "question", "material", "full"] | None = None
    entityId: str | None = None


class TutorMemoryUpdateIn(BaseModel):
    """New words for a memory, or ``renew`` to keep it for longer."""

    text: str | None = Field(default=None, min_length=3, max_length=300)
    renew: bool = False


class TutorReplayIn(BaseModel):
    checkpointId: str = Field(min_length=1)


class TutorForkIn(BaseModel):
    checkpointId: str = Field(min_length=1)
    question: str | None = Field(default=None, max_length=8000)


class AdminAstraThreadCreateIn(BaseModel):
    context: AstraPageIn | None = None
    title: str | None = Field(default=None, max_length=120)
    firstMessage: str | None = Field(default=None, max_length=8000)


class AdminAstraMessageIn(BaseModel):
    context: AstraPageIn | None = None
    content: str = Field(min_length=1, max_length=8000)


class AdminAstraStreamStopIn(BaseModel):
    """Optional stream id from the ``streamStarted`` SSE event."""

    streamId: str | None = Field(default=None, min_length=1)


class AdminAstraResumeIn(BaseModel):
    """Approve or reject a paused admin action. Does not send a new chat message."""

    approved: bool
    actionId: str | None = Field(default=None, min_length=1)
    args: dict | None = None
    stream: bool = False


class CenterAstraThreadCreateIn(BaseModel):
    context: AstraPageIn | None = None
    title: str | None = Field(default=None, max_length=120)
    firstMessage: str | None = Field(default=None, max_length=8000)


class CenterAstraMessageIn(BaseModel):
    context: AstraPageIn | None = None
    content: str = Field(min_length=1, max_length=8000)


class CenterAstraStreamStopIn(BaseModel):
    streamId: str | None = Field(default=None, min_length=1)


class CenterAstraResumeIn(BaseModel):
    """Approve or reject a paused Tutor Astra action."""

    approved: bool
    actionId: str | None = Field(default=None, min_length=1)
    args: dict | None = None
    stream: bool = False


class CenterTokenCheckoutIn(BaseModel):
    packCode: str = Field(min_length=1, max_length=64)


class CenterTokenVerifyIn(BaseModel):
    reference: str = Field(min_length=1, max_length=128)
