from django import forms
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.forms import formset_factory
from .models import Category, Item, Rule, Tag


class LocalDateTime(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%dT%H:%M", **kwargs)


class ReservationForm(forms.Form):
    purpose = forms.CharField(label="借用用途", max_length=300, widget=forms.TextInput(attrs={"placeholder": "例如：周末社团活动拍摄"}))
    items = forms.ModelMultipleChoiceField(label="选择主物品（可以多选）", queryset=Item.objects.all(), widget=forms.SelectMultiple(attrs={"size": 8}))
    start = forms.DateTimeField(label="开始时间", widget=LocalDateTime())
    end = forms.DateTimeField(label="约定归还时间", widget=LocalDateTime())
    substitute = forms.BooleanField(label="接受管理员维护的同等替代物品", required=False)
    notes = forms.CharField(label="备注", max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            raise ValidationError("归还时间必须晚于开始时间。")
        return data


class FlexibleForm(forms.Form):
    purpose = forms.CharField(label="借用用途", max_length=300)
    hours = forms.DecimalField(label="连续借用时长（小时，1 天填 24）", min_value=.25, max_value=720, decimal_places=2)
    preference = forms.ChoiceField(label="推荐偏好", choices=[("time", "时间优先"), ("item", "指定物品优先")])
    notes = forms.CharField(label="备注", required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))


class DemandForm(forms.Form):
    category = forms.ModelChoiceField(label="类别", queryset=Category.objects.all())
    item = forms.ModelChoiceField(label="优先物品（可选）", queryset=Item.objects.all(), required=False)
    quantity = forms.IntegerField(label="数量", min_value=1, max_value=10, initial=1)
    tags = forms.ModelMultipleChoiceField(label="必需规格标签", queryset=Tag.objects.all(), required=False)
    models = forms.CharField(label="允许型号（英文逗号分隔，可留空）", max_length=500, required=False)
    substitute = forms.BooleanField(label="指定物品允许替代", required=False)

    def clean(self):
        data = super().clean()
        if data.get("item") and data.get("category") and data["item"].category_id != data["category"].pk:
            raise ValidationError("优先物品与所选类别不一致。")
        return data


class WindowForm(forms.Form):
    start = forms.DateTimeField(label="窗口开始", widget=LocalDateTime())
    end = forms.DateTimeField(label="窗口结束", widget=LocalDateTime())


DemandSet = formset_factory(DemandForm, extra=0, min_num=1, max_num=10, validate_min=True, validate_max=True)
WindowSet = formset_factory(WindowForm, extra=0, min_num=1, max_num=10, validate_min=True, validate_max=True)


class ItemForm(forms.ModelForm):
    revision = forms.IntegerField(required=False, widget=forms.HiddenInput())
    accessories_text = forms.CharField(label="标准附件（每行：名称|数量）", required=False, widget=forms.Textarea(attrs={"rows": 4, "placeholder": "电池|2\n充电器|1"}))
    new_tags = forms.CharField(label="新增规格标签（英文逗号分隔）", required=False, max_length=300)

    class Meta:
        model = Item
        fields = ["code", "name", "category", "brand", "model", "parameters", "location", "description", "status", "bookable", "approval_mode", "inspection_mode", "tags", "substitutes"]
        widgets = {"parameters": forms.Textarea(attrs={"rows": 2}), "description": forms.Textarea(attrs={"rows": 3})}

    def clean_accessories_text(self):
        result = []
        for line in self.cleaned_data.get("accessories_text", "").splitlines():
            if not line.strip():
                continue
            try:
                name, amount = line.rsplit("|", 1)
                amount = int(amount)
                if not name.strip() or len(name.strip()) > 60 or not 1 <= amount <= 1000:
                    raise ValueError
            except ValueError:
                raise ValidationError("附件请按“名称|数量”填写，每行一项，数量 1 至 1000。")
            result.append({"name": name.strip(), "quantity": amount})
        return result

    def clean(self):
        data = super().clean()
        category = data.get("category")
        if category and any(i.category_id != category.pk or i.pk == self.instance.pk for i in data.get("substitutes", [])):
            self.add_error("substitutes", "替代关系只能选择同类别的其他实物。")
        return data


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "code"]


class TagForm(forms.ModelForm):
    class Meta:
        model = Tag
        fields = ["name"]


class RuleForm(forms.ModelForm):
    class Meta:
        model = Rule
        fields = ["name", "handling_open", "handling_close", "slot_minutes", "max_days", "advance_days", "max_items", "pickup_early_minutes", "reminder_minutes", "waitlist_cooldown_minutes", "max_photos", "photo_mb"]
        labels = {"name": "社团名称", "handling_open": "借还办理开始（小时）", "handling_close": "借还办理结束（小时）", "slot_minutes": "预约粒度（分钟）", "max_days": "单次最长借用天数", "advance_days": "最多提前预约天数", "max_items": "每单主物品数量上限", "pickup_early_minutes": "允许提前领用（分钟）", "reminder_minutes": "到期前提醒（分钟）", "waitlist_cooldown_minutes": "候补机会提醒冷却（分钟）", "max_photos": "每份检查记录照片上限", "photo_mb": "单张照片上限（MB）"}

    def clean(self):
        data = super().clean()
        bounds = {"handling_open": (0, 23), "handling_close": (1, 24), "max_days": (1, 30),
                  "advance_days": (1, 365), "max_items": (1, 10), "pickup_early_minutes": (0, 120),
                  "reminder_minutes": (1, 1440), "waitlist_cooldown_minutes": (1, 1440), "max_photos": (1, 12), "photo_mb": (1, 10)}
        for key, (low, high) in bounds.items():
            if data.get(key) is not None and not low <= data[key] <= high:
                self.add_error(key, f"允许范围 {low}—{high}。")
        if data.get("handling_open", 0) >= data.get("handling_close", 24):
            self.add_error("handling_close", "办理结束必须晚于开始。")
        if data.get("slot_minutes") not in {15, 30, 60}:
            self.add_error("slot_minutes", "支持 15、30、60 分钟。")
        return data


class MemberForm(forms.Form):
    username = forms.RegexField(label="成员账号", regex=r"^[\w.@+-]+$", max_length=150)
    display_name = forms.CharField(label="成员姓名", max_length=50)


class DescriptionForm(forms.Form):
    description = forms.CharField(label="问题描述", max_length=3000, widget=forms.Textarea(attrs={"rows": 5}))
