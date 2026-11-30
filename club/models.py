import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q, F
from django.utils import timezone

USER = settings.AUTH_USER_MODEL


class Rule(models.Model):
    """One club. This singleton is also the first lock for every business write."""
    name = models.CharField(max_length=60, default="青禾社团")
    handling_open = models.PositiveSmallIntegerField(default=8)
    handling_close = models.PositiveSmallIntegerField(default=22)
    slot_minutes = models.PositiveSmallIntegerField(default=30)
    max_days = models.PositiveSmallIntegerField(default=14)
    advance_days = models.PositiveSmallIntegerField(default=60)
    max_items = models.PositiveSmallIntegerField(default=5)
    pickup_early_minutes = models.PositiveSmallIntegerField(default=30)
    reminder_minutes = models.PositiveSmallIntegerField(default=30)
    waitlist_cooldown_minutes = models.PositiveSmallIntegerField(default=30)
    max_photos = models.PositiveSmallIntegerField(default=6)
    photo_mb = models.PositiveSmallIntegerField(default=5)
    version = models.PositiveIntegerField(default=1)


class Category(models.Model):
    name = models.CharField("类别名称", max_length=50, unique=True)
    code = models.SlugField("类别代码", max_length=24, unique=True)
    color = models.CharField(max_length=7, default="#19adc5")

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.CharField("标签", max_length=40, unique=True)

    def __str__(self):
        return self.name


class Item(models.Model):
    class Status(models.TextChoices):
        NORMAL = "normal", "正常"
        CHECK = "check", "待检查"
        DAMAGED = "damaged", "损坏"
        REPAIR = "repair", "维修中"
        RETIRED = "retired", "停用"

    class Mode(models.TextChoices):
        FULL = "full", "完整处理"
        SIMPLE = "simple", "简化处理"

    code = models.CharField("物品编号", max_length=40, unique=True)
    name = models.CharField("物品名称", max_length=100)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, verbose_name="类别")
    brand = models.CharField("品牌", max_length=60, blank=True)
    model = models.CharField("型号", max_length=60, blank=True)
    parameters = models.TextField("主要参数", blank=True, max_length=2000)
    location = models.CharField("存放位置", max_length=100)
    description = models.TextField("使用说明", blank=True, max_length=3000)
    status = models.CharField("运行状态", max_length=12, choices=Status.choices, default=Status.NORMAL)
    bookable = models.BooleanField("允许预约", default=True)
    approval_mode = models.CharField("审批方式", max_length=8, choices=Mode.choices, default=Mode.FULL)
    inspection_mode = models.CharField("借还检查", max_length=8, choices=Mode.choices, default=Mode.FULL)
    tags = models.ManyToManyField(Tag, blank=True, verbose_name="规格标签")
    substitutes = models.ManyToManyField("self", blank=True, verbose_name="可替代物品")
    created_at = models.DateTimeField(auto_now_add=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["category_id", "code"]

    def __str__(self):
        return f"{self.code} · {self.name}"


class Accessory(models.Model):
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="accessories")
    name = models.CharField(max_length=60)
    quantity = models.PositiveSmallIntegerField(default=1)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="accessory_positive_quantity")]


class Booking(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待审批"
        WAITLISTED = "waitlisted", "候补中"
        APPROVED = "approved", "已批准"
        IN_USE = "in_use", "借用中"
        COMPLETED = "completed", "已完成"
        NEEDS_ADJUSTMENT = "needs_adjustment", "待调整"
        REJECTED = "rejected", "已驳回"
        CANCELLED = "cancelled", "已取消"
        EXPIRED = "expired", "已过期"

    owner = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="bookings")
    purpose = models.CharField(max_length=300)
    notes = models.TextField(blank=True, max_length=2000)
    requirements = models.JSONField(default=list)
    windows = models.JSONField(default=list)
    duration_minutes = models.PositiveIntegerField()
    preference = models.CharField(max_length=8, default="time")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    current_plan = models.ForeignKey("Plan", on_delete=models.SET_NULL, null=True, blank=True, related_name="current_for")
    proposed_plan = models.ForeignKey("Plan", on_delete=models.SET_NULL, null=True, blank=True, related_name="proposed_for")
    queue_at = models.DateTimeField(default=timezone.now)
    version = models.PositiveIntegerField(default=1)
    fingerprint = models.CharField(max_length=64)
    last_offer_at = models.DateTimeField(null=True, blank=True)
    demo_key = models.CharField(max_length=80, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(
            fields=["owner", "fingerprint"],
            condition=Q(status__in=["pending", "waitlisted", "approved", "in_use", "needs_adjustment"]),
            name="unique_active_member_demand",
        )]

    @property
    def number(self):
        return f"CLB-{self.pk:05d}"

    @property
    def is_overdue(self):
        return self.status == self.Status.IN_USE and self.current_plan and self.current_plan.end < timezone.now() and self.loans.filter(returned_at__isnull=True).exists()


class Plan(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="plans")
    number = models.PositiveIntegerField()
    start = models.DateTimeField()
    end = models.DateTimeField()
    status = models.CharField(max_length=12, default="draft")
    requirements = models.JSONField(default=list)
    windows = models.JSONField(default=list)
    rule_snapshot = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["booking", "number"], name="unique_plan_revision"),
            models.CheckConstraint(condition=Q(end__gt=F("start")), name="plan_valid_interval"),
        ]


class PlanItem(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    snapshot = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plan", "item"], name="unique_item_in_plan")]


class Occupancy(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="occupancies")
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    start = models.DateTimeField()
    end = models.DateTimeField()
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(end__gt=F("start")), name="occupancy_valid_interval"),
            models.UniqueConstraint(fields=["plan", "item"], name="unique_plan_occupancy"),
        ]
        indexes = [models.Index(fields=["item", "active", "start", "end"])]


class Decision(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="decisions")
    actor = models.ForeignKey(USER, on_delete=models.PROTECT, null=True)
    action = models.CharField(max_length=20)
    reason = models.TextField(blank=True)
    fairness = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class Credit(models.Model):
    """Approved planned item minutes, independent from actual loan time."""
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="credits")
    owner = models.ForeignKey(USER, on_delete=models.PROTECT)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    week = models.DateField()
    minutes = models.PositiveIntegerField()
    active = models.BooleanField(default=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "category", "week", "active"])]


class FairBatch(models.Model):
    actor = models.ForeignKey(USER, on_delete=models.PROTECT)
    strategy = models.CharField(max_length=40, default="category-week-v1")
    snapshot = models.JSONField(default=dict)
    results = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)


class Loan(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="loans")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    borrower = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="loans")
    checked_out_at = models.DateTimeField(default=timezone.now)
    returned_at = models.DateTimeField(null=True, blank=True)
    checkout_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="checkouts")
    return_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="returns", null=True)
    snapshot = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(returned_at__isnull=True) | Q(returned_at__gte=F("checked_out_at")), name="loan_return_after_checkout"),
            models.UniqueConstraint(fields=["plan", "item"], name="unique_plan_loan"),
            models.UniqueConstraint(fields=["item"], condition=Q(returned_at__isnull=True), name="one_active_physical_loan"),
        ]

    @property
    def is_overdue(self):
        return not self.returned_at and self.plan.end < timezone.now()


class Inspection(models.Model):
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="inspections")
    phase = models.CharField(max_length=12)
    actor = models.ForeignKey(USER, on_delete=models.PROTECT)
    checklist = models.JSONField(default=list)
    notes = models.TextField(blank=True, max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)


def private_photo_path(instance, filename):
    return f"inspections/{uuid.uuid4().hex}.jpg"


class Photo(models.Model):
    inspection = models.ForeignKey(Inspection, on_delete=models.PROTECT, related_name="photos")
    image = models.FileField(upload_to=private_photo_path)
    created_at = models.DateTimeField(auto_now_add=True)


class Fault(models.Model):
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="faults")
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, null=True, blank=True)
    reporter = models.ForeignKey(USER, on_delete=models.PROTECT)
    description = models.TextField(max_length=3000)
    status = models.CharField(max_length=12, default="reported")
    resolution = models.TextField(blank=True, max_length=3000)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)


class Notice(models.Model):
    owner = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="notices")
    title = models.CharField(max_length=120)
    body = models.TextField()
    url = models.CharField(max_length=200)
    event_key = models.CharField(max_length=180, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class Task(models.Model):
    event_key = models.CharField(max_length=180, unique=True)
    kind = models.CharField(max_length=20, default="notice")
    payload = models.JSONField(default=dict)
    due_at = models.DateTimeField(default=timezone.now)
    done_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta:
        indexes = [models.Index(fields=["done_at", "due_at"])]


class Audit(models.Model):
    actor = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True)
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, null=True, blank=True, related_name="timeline")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, null=True, blank=True)
    action = models.CharField(max_length=80)
    result = models.CharField(max_length=20, default="成功")
    reason = models.TextField(blank=True)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
