"""
Custom Email Backend مع التحقق الافتراضي من شهادة SSL وخيار صريح للسيرفرات القديمة
"""
import ssl
from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend


class SSLEmailBackend(SMTPBackend):
    """Email backend يتحقق من SSL افتراضياً، ولا يتجاهله إلا بتفعيل EMAIL_ALLOW_INSECURE_SSL"""

    @staticmethod
    def _get_ssl_context():
        if getattr(settings, "EMAIL_ALLOW_INSECURE_SSL", False):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        return ssl.create_default_context()

    def open(self):
        if self.connection:
            return False

        connection_params = {}
        if self.timeout is not None:
            connection_params['timeout'] = self.timeout
        if self.use_ssl:
            connection_params['context'] = self._get_ssl_context()

        try:
            self.connection = self.connection_class(
                self.host, self.port, **connection_params
            )

            if self.use_tls:
                self.connection.ehlo()
                self.connection.starttls(context=self._get_ssl_context())
                self.connection.ehlo()

            if self.username and self.password:
                self.connection.login(self.username, self.password)

            return True
        except Exception:
            if not self.fail_silently:
                raise
