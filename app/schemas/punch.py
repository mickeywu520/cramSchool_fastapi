"""Punch clock schemas - mirror Rust receiver GcpPunchEvent (tolerant)."""

from datetime import date

from pydantic import BaseModel, Field


class PunchDevice(BaseModel):
    maker: str = "SOYAL"
    model: str = "AR837EF"
    node_id: int = 1
    ip: str = ""
    source_sub_code: int | None = None
    port_number: int | None = None
    classroom: str | None = None

    model_config = {"extra": "ignore"}


class PunchEventInfo(BaseModel):
    function_code: int = 11
    event_code: str = "M11"
    description: str = ""
    door_no: int | None = None

    model_config = {"extra": "ignore"}


class PunchCard(BaseModel):
    uid_hex: str = ""
    uid_decimal: int | None = None
    card_number_hi: int | None = None
    card_number_lo: int | None = None
    # 向後相容別名 (PRD §5.2 預留, receiver 未來可能改送這些)
    site_code: int | None = None
    card_code: int | None = None

    model_config = {"extra": "ignore", "populate_by_name": True}


class PunchPerson(BaseModel):
    alias: str | None = None
    user_id: str | None = None

    model_config = {"extra": "ignore"}


class PunchType(BaseModel):
    punch_type: str = "unknown"
    duty_code: int | None = None
    duty_label: str | None = None

    model_config = {"extra": "ignore"}


class PunchIngestedBy(BaseModel):
    receiver_id: str = ""

    model_config = {"extra": "ignore"}


class GcpPunchEvent(BaseModel):
    schema_version: str = "v1"
    event_id: str
    message_type: str = "punch_event"
    occurred_at: str
    received_at: str | None = None
    # 打卡機所在教室；新版放 device.classroom，這裡保留最外層寫法
    classroom: str | None = None
    device: PunchDevice = Field(default_factory=PunchDevice)
    event: PunchEventInfo = Field(default_factory=PunchEventInfo)
    card: PunchCard
    person: PunchPerson | None = None
    punch: PunchType | None = None
    ingested_by: PunchIngestedBy | None = None
    raw_message: str = ""

    model_config = {"extra": "ignore"}


class PunchIngestRequest(BaseModel):
    events: list[GcpPunchEvent]

    model_config = {"extra": "ignore"}


class PunchIngestItemResult(BaseModel):
    event_id: str
    status: str
    student_id: int | None = None
    student_name: str | None = None
    stored: bool = False
    class_attendance_id: int | None = None
    course_id: int | None = None
    session_type: str | None = None
    session_ref: int | None = None
    attendance_status: str | None = None


class PunchIngestResponse(BaseModel):
    received: int
    stored: int
    results: list[PunchIngestItemResult]


class StudentPunchSummary(BaseModel):
    student_id: int
    student_name: str = ""
    remark: str | None = None
    punch_count: int = 0
    first_punch: str | None = None
    last_punch: str | None = None


class CoursePunchGroup(BaseModel):
    course_id: int | None = None
    course_name: str
    start_time: str | None = None
    end_time: str | None = None
    students: list[StudentPunchSummary] = []


class BranchPunchGroup(BaseModel):
    branch: str
    courses: list[CoursePunchGroup] = []


class ManualPunchRequest(BaseModel):
    student_id: int
    punch_date: date
    punch_time: str
    course_id: int | None = None
    branch_id: int | None = None


class AttendanceEventResponse(BaseModel):
    """當天所有打卡紀錄（逐筆）。"""

    id: int
    event_id: str
    student_id: int | None = None
    student_name: str | None = None
    card_number: str | None = None
    occurred_at: str | None = None
    classroom: str | None = None
    event_code: str | None = None
    class_attendance_id: int | None = None


class AttendanceDailyResponse(BaseModel):
    student_id: int
    student_name: str
    card_number: str | None = None
    punch_date: str
    first_punch: str | None = None
    last_punch: str | None = None
    punch_count: int = 0

    model_config = {"from_attributes": True}


class ClassAttendanceResponse(BaseModel):
    id: int
    student_id: int
    student_name: str
    card_number: str | None = None
    course_id: int
    course_name: str
    attendance_date: str
    session_type: str
    session_ref: int
    status: str
    first_punch: str | None = None
    last_punch: str | None = None
    late_minutes: int | None = None
    punch_count: int = 0
    leave_id: int | None = None
    leave_type: str | None = None
