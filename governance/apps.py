from django.apps import AppConfig
from django.core.checks import Error, Warning as CheckWarning, Tags, register
import logging

logger = logging.getLogger(__name__)


@register(Tags.models)
def check_governance_allowlist_integrity(app_configs, **kwargs):
    """
    فحص سلامة قائمة المصادر المسموحة في الحوكمة وتطابقها مع بوابة المحاسبة
    (In-memory check without DB queries).
    """
    errors = []
    try:
        from governance.services.source_linkage_service import SourceLinkageService
        from governance.services.accounting_gateway import AccountingGateway

        model_errors = SourceLinkageService.validate_allowlist_models()
        for err_msg in model_errors:
            errors.append(
                Error(
                    err_msg,
                    hint="أزل الموديلات غير الموجودة من SourceLinkageService.ALLOWED_SOURCES أو انقل المفاتيح الافتراضية إلى VIRTUAL_SOURCES.",
                    id="governance.E001",
                )
            )

        expected_gateway_sources = SourceLinkageService.ALLOWED_SOURCES | SourceLinkageService.VIRTUAL_SOURCES
        if AccountingGateway.ALLOWED_SOURCES != expected_gateway_sources:
            errors.append(
                Error(
                    "AccountingGateway.ALLOWED_SOURCES is out of sync with SourceLinkageService.",
                    hint="يجب اشتقاق AccountingGateway.ALLOWED_SOURCES مباشرة من SourceLinkageService.ALLOWED_SOURCES | SourceLinkageService.VIRTUAL_SOURCES.",
                    id="governance.E002",
                )
            )

        overlap = SourceLinkageService.ALLOWED_SOURCES & SourceLinkageService.VIRTUAL_SOURCES
        if overlap:
            errors.append(
                Error(
                    f"Overlap detected between ALLOWED_SOURCES and VIRTUAL_SOURCES: {sorted(overlap)}",
                    hint="كل مصدر يجب أن يكون إما موديل فعلي في ALLOWED_SOURCES أو مفتاح افتراضي في VIRTUAL_SOURCES فقط.",
                    id="governance.E003",
                )
            )
    except Exception as exc:
        errors.append(
            Error(
                f"Failed to run governance allowlist integrity check: {exc}",
                id="governance.E004",
            )
        )
    return errors


@register(Tags.security, deploy=True)
def check_celery_production_broker(app_configs, **kwargs):
    """
    تحذير نشر إذا كان الإنتاج يعمل بـ Celery Broker مفقود أو memory://
    """
    warnings = []
    from django.conf import settings
    if not settings.DEBUG:
        broker = (getattr(settings, 'CELERY_BROKER_URL', '') or '').strip()
        if not broker or broker.startswith('memory://'):
            warnings.append(
                CheckWarning(
                    "CELERY_BROKER_URL is empty or uses 'memory://' in production (DEBUG=False).",
                    hint="اضبط CELERY_BROKER_URL أو REDIS_URL (مثل redis://...) لضمان عمل مهام Celery المجدولة عبر workers.",
                    id="governance.W001",
                )
            )
    return warnings


class GovernanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "governance"
    
    def ready(self):
        """
        Initialize governance system when Django starts.
        
        ✅ PERFORMANCE: Simplified startup - minimal DB queries
        """
        # Only run during normal Django startup, not during migrations
        import sys
        if 'migrate' in sys.argv or 'makemigrations' in sys.argv:
            return
            
        try:
            # ✅ PERFORMANCE: Skip AuthorityService validation (heavy operation)
            # This validation is deferred to runtime when actually needed
            pass
            
            # Initialize payroll signal adapters
            try:
                from .signals import payroll_signals
            except ImportError as e:
                logger.warning(f"Could not initialize payroll signal adapters: {e}")
            except Exception as e:
                logger.error(f"Payroll signal adapter initialization failed: {e}", exc_info=True)
            
            # Initialize auto-activation signals
            try:
                from .signals import auto_activation
            except ImportError as e:
                logger.warning(f"Could not initialize auto-activation signals: {e}")
            except Exception as e:
                logger.error(f"Auto-activation signal initialization failed: {e}", exc_info=True)
            
            # Initialize security signals
            try:
                from .signals import security_signals
                from .middleware import security_middleware
            except Exception as e:
                logger.warning(f"Could not initialize security signals: {e}")
            
            # ✅ PERFORMANCE: Lightweight health check (no heavy DB queries)
            try:
                from .signals.auto_activation import GovernanceAutoActivation
                
                # فحص صحة Governance (lightweight - in-memory only)
                health = GovernanceAutoActivation.is_governance_healthy()
                
                if not health.get('healthy', False):
                    logger.warning("🔴 Governance غير صحي عند بدء التشغيل")
                    
                    # محاولة التفعيل التلقائي (lightweight)
                    if GovernanceAutoActivation.ensure_governance_active():
                        pass
                    else:
                        logger.warning("⚠️ فشل التفعيل التلقائي لـ Governance عند بدء التشغيل")
                    
            except Exception as e:
                logger.warning(f"فشل فحص/تفعيل Governance عند بدء التشغيل: {e}")
                
        except ImportError as e:
            logger.warning(f"Could not initialize governance system: {e}")
        except Exception as e:
            logger.error(f"Governance system initialization failed: {e}", exc_info=True)
