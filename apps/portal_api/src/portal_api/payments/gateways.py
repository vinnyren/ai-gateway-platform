"""按配置创建已启用的支付渠道适配器。"""

from gw_domain.payments import Channel
from portal_api.payments.alipay import AlipayGateway
from portal_api.payments.base import PaymentGateway
from portal_api.payments.local import LocalGateway
from portal_api.payments.sandbox import SandboxGateway
from portal_api.payments.wechat import WechatPayGateway
from portal_api.settings import Settings


def notify_url(settings: Settings, channel: Channel) -> str:
    base = settings.payment_notify_base_url.rstrip("/")
    return f"{base}/api/v1/payments/{channel.value}/notify" if base else ""


def build_gateways(settings: Settings) -> dict[Channel, PaymentGateway]:
    gateways: dict[Channel, PaymentGateway] = {}
    if settings.local_clearing_socket:
        if settings.env != "e2e" or settings.alipay_app_id or settings.wechat_mchid:
            raise ValueError("local settlement requires the isolated e2e environment")
        return {
            Channel.SANDBOX: LocalGateway(
                settings.payment_sandbox_secret.get_secret_value(), settings.local_clearing_socket
            )
        }
    if settings.alipay_app_id:
        gateways[Channel.ALIPAY] = AlipayGateway(
            app_id=settings.alipay_app_id,
            private_key=settings.alipay_private_key.get_secret_value(),
            alipay_public_key=settings.alipay_public_key,
            notify_url=notify_url(settings, Channel.ALIPAY),
            gateway_url=settings.alipay_gateway_url,
        )
    if settings.wechat_mchid:
        gateways[Channel.WECHAT] = WechatPayGateway(
            mchid=settings.wechat_mchid,
            appid=settings.wechat_appid,
            serial_no=settings.wechat_serial_no,
            private_key=settings.wechat_private_key.get_secret_value(),
            platform_public_key=settings.wechat_platform_public_key,
            platform_serial=settings.wechat_platform_serial,
            apiv3_key=settings.wechat_apiv3_key.get_secret_value(),
            notify_url=notify_url(settings, Channel.WECHAT),
            base_url=settings.wechat_base_url,
        )
    secret = settings.payment_sandbox_secret.get_secret_value()
    if secret and settings.env != "prod":
        gateways[Channel.SANDBOX] = SandboxGateway(secret)
    return gateways
