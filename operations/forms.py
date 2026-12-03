from datetime import date, timedelta

from django import forms
from django.db.models import Q
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .domain import expiration_for
from .models import Account, Route, Van


class LoginForm(forms.Form):
    username = forms.CharField(max_length=150, label="Username", widget=forms.TextInput(attrs={"autocomplete": "username", "autocapitalize": "none"}))
    password = forms.CharField(max_length=256, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def clean_username(self):
        return self.cleaned_data["username"].lower()


class AccountForm(forms.ModelForm):
    password = forms.CharField(
        max_length=256, required=False, label="Password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="Use at least 12 characters.",
    )

    class Meta:
        model = Account
        fields = ("username", "first_name", "last_name", "role", "is_active")
        labels = {"is_active": "Account active", "first_name": "First name", "last_name": "Last name"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        if self.instance.pk:
            self.fields["role"].disabled = True
            self.fields["password"].help_text = "Leave this empty to keep the current password. A new password requires at least 12 characters."
        else:
            self.fields["password"].required = True

    def clean_username(self):
        username = self.cleaned_data["username"].lower()
        if Account.objects.filter(username__iexact=username).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This username is already in use.")
        return username

    def clean_password(self):
        password = self.cleaned_data["password"]
        if password:
            candidate = Account(**{name: self.cleaned_data.get(name, "") for name in ("username", "first_name", "last_name")})
            validate_password(password, candidate)
        return password


class VanForm(forms.ModelForm):
    class Meta:
        model = Van
        fields = ("code", "registration", "notes", "active")
        labels = {"code": "Van number", "registration": "Registration plate", "active": "Van active"}
        help_texts = {"notes": "Optional. Visible to administrators."}

    def clean_code(self):
        return self.cleaned_data["code"].upper()

    def clean_registration(self):
        return self.cleaned_data["registration"].upper()


class DriverChoice(forms.ModelChoiceField):
    def label_from_instance(self, account):
        return account.label


class VanChoice(forms.ModelChoiceField):
    def label_from_instance(self, van):
        return f"{van.code} · {van.registration}"


class AssignmentForm(forms.Form):
    service_date = forms.DateField(label="Assignment date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    driver = DriverChoice(queryset=Account.objects.none())
    van = VanChoice(queryset=Van.objects.none())
    name = forms.CharField(max_length=80, label="Route name")
    drop_count = forms.IntegerField(min_value=1, max_value=250, label="Number of drops", initial=20)
    instructions = forms.CharField(max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 3}))
    stops = forms.CharField(
        max_length=30300, required=False, label="Drop labels", widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional. Enter one label per line, in delivery order. Any remaining drops get numbered labels.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["driver"].queryset = Account.objects.filter(role=Account.Role.DRIVER, is_active=True).order_by("first_name", "username")
        self.fields["van"].queryset = Van.objects.filter(active=True)

    def clean_service_date(self):
        day = self.cleaned_data["service_date"]
        if day > date.max - timedelta(days=3):
            raise forms.ValidationError("Choose a valid assignment date.")
        if expiration_for(day) <= timezone.now():
            raise forms.ValidationError("That date is outside the retention window.")
        return day

    def clean(self):
        cleaned = super().clean()
        labels = [line.strip() for line in cleaned.get("stops", "").splitlines() if line.strip()]
        if any(len(label) > 120 for label in labels):
            self.add_error("stops", "Use 120 characters or fewer for each drop label.")
        if cleaned.get("drop_count") and len(labels) > cleaned["drop_count"]:
            self.add_error("stops", "There are more labels than assigned drops.")
        cleaned["labels"] = labels
        return cleaned


class ReassignForm(forms.Form):
    driver = DriverChoice(queryset=Account.objects.none())
    van = VanChoice(queryset=Van.objects.none())
    reason = forms.CharField(max_length=250, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, shift, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["driver"].queryset = Account.objects.filter(role=Account.Role.DRIVER).filter(
            Q(is_active=True) | Q(pk=shift.driver_id)
        ).order_by("first_name", "username")
        self.fields["van"].queryset = Van.objects.filter(Q(active=True) | Q(pk=shift.van_id))


class ReasonForm(forms.Form):
    reason = forms.CharField(max_length=250, widget=forms.Textarea(attrs={"rows": 3}))


class RouteDetailsForm(forms.ModelForm):
    class Meta:
        model = Route
        fields = ("name", "instructions")
        labels = {"name": "Route name"}
        widgets = {"instructions": forms.Textarea(attrs={"rows": 4, "maxlength": 2000})}
        help_texts = {"instructions": "Visible to the assigned driver."}

    def clean_instructions(self):
        value = self.cleaned_data["instructions"]
        if len(value) > 2000:
            raise forms.ValidationError("Use 2,000 characters or fewer.")
        return value
