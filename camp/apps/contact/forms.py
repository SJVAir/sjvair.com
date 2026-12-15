from django import forms

from django_recaptcha.fields import ReCaptchaField
from model_utils import Choices

from camp.apps.contact.emails import ContactEmail
from camp.utils.forms import VisibleReCaptchaV2Checkbox


class ContactForm(forms.Form):
    TOPICS = Choices(
        ('Bug', 'Bug or Technical Issue'),
        ('Feedback', 'Feature Suggestion or App Feedback'),
        ('Media', 'Media Inquiry'),
        ('Report', 'Report a shared dashboard'),
        ('General', 'General'),
    )

    name = forms.CharField(max_length=100)
    email = forms.EmailField()
    topic = forms.ChoiceField(choices=TOPICS)
    subject = forms.CharField(max_length=79)
    message = forms.CharField(widget=forms.Textarea)
    captcha = ReCaptchaField(label='', widget=VisibleReCaptchaV2Checkbox)

    def send_email(self):
        assert self.is_valid()

        # Queued: rendering and sending happen on a Huey task, so the context
        # must pickle (the captcha token isn't needed in the email).
        context = {key: value for key, value in self.cleaned_data.items() if key != 'captcha'}
        ContactEmail.schedule(context=context, reply_to=[context['email']])
