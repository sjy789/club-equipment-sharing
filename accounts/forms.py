from django import forms
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from .models import Invitation, User


class StudentIDField(forms.RegexField):
    def __init__(self, **kwargs):
        super().__init__(r"^[A-Za-z0-9_-]+$", max_length=32, label="学号",
                         error_messages={"invalid": "学号可用字母、数字、短横线和下划线。"}, **kwargs)

    def to_python(self, value):
        return super().to_python(value).upper()


class ApplicationForm(forms.Form):
    display_name = forms.CharField(label="真实姓名", max_length=50,
        widget=forms.TextInput(attrs={"autocomplete": "name", "placeholder": "与社团名册一致"}))
    student_id = StudentIDField(widget=forms.TextInput(attrs={"placeholder": "可用于登录", "autocomplete": "off"}))
    email = forms.EmailField(label="校园邮箱（选填）", required=False, max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete": "email", "placeholder": "仅作联系使用"}))


class RegistrationForm(ApplicationForm):
    username = UsernameField(label="登录账号", max_length=150, validators=User._meta.get_field("username").validators,
        widget=forms.TextInput(attrs={"autocomplete": "username", "placeholder": "设置一个登录名"}))
    invite_code = forms.CharField(label="社团邀请码", max_length=80,
        widget=forms.PasswordInput(attrs={"autocomplete": "off", "placeholder": "由社团管理员发放"}))
    password1 = forms.CharField(label="设置密码", strip=False, max_length=4096,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "placeholder": "至少 12 位"}))
    password2 = forms.CharField(label="确认密码", strip=False, max_length=4096,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "placeholder": "再次输入密码"}))
    agree = forms.BooleanField(label="我已阅读并同意社团共享与借用规则",
                               error_messages={"required": "请阅读并同意共享与借用规则。"})
    field_order = ["display_name", "student_id", "username", "email", "invite_code", "password1", "password2", "agree"]

    def clean(self):
        data = super().clean()
        password = data.get("password1")
        if password and data.get("password2") and password != data["password2"]:
            self.add_error("password2", "两次密码不一致。")
        if password:
            user = User(**{k: data[k] for k in ("display_name", "student_id", "email", "username") if k in data})
            try:
                validate_password(password, user)
            except ValidationError as error:
                self.add_error("password1", error)
        return data


class InvitationForm(forms.Form):
    kind = forms.ChoiceField(label="邀请码类型", choices=Invitation.Kind.choices)
    label = forms.CharField(label="用途备注", required=False, max_length=60,
                            widget=forms.TextInput(attrs={"placeholder": "例如 春季招新"}))
    days = forms.IntegerField(label="有效天数", min_value=1, max_value=365, initial=7)
    max_uses = forms.IntegerField(label="可用人数", min_value=1, max_value=10000, initial=100, required=False)
    bound_name = forms.CharField(label="指定成员姓名", max_length=50, required=False)
    bound_student_id = StudentIDField(required=False)

    def clean(self):
        data = super().clean()
        if data.get("kind") == Invitation.Kind.PERSONAL:
            data["max_uses"] = 1
            for field in ("bound_name", "bound_student_id"):
                if not data.get(field):
                    self.add_error(field, "请填写已核实的成员信息。")
        else:
            data["bound_name"] = data["bound_student_id"] = ""
            if not data.get("max_uses"):
                self.add_error("max_uses", "请填写可用人数。")
        return data
