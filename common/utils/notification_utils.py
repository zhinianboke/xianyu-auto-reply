"""
通知工具函数

提供各种通知渠道的发送功能
"""
from __future__ import annotations

import asyncio
import os
import re
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
from email.mime.application import MIMEApplication
from typing import Any, Dict, Optional

from loguru import logger
from pydantic import TypeAdapter, ValidationError

from common.services.email_log_service import record_email_log
from common.utils.notification_config import parse_notification_config
from common.utils.notification_retry import NOTIFICATION_TIMEOUT_SECONDS, retry_notification
# 保留公共导出路径，HTTP渠道独立维护，避免单个文件超过500行。
from common.utils.notification_http import (
    send_bark_notification,
    send_dingtalk_notification,
    send_feishu_notification,
    send_pushplus_notification,
    send_telegram_notification,
    send_webhook_notification,
    send_wechat_notification,
)

_SMTP_TLS_VALUE = TypeAdapter(bool)


class _SMTPPartialDelivery(smtplib.SMTPRecipientsRefused):
    """部分收件人已接收，不能向同一收件人列表再投递。"""


def _send_smtp_message_blocking(
    smtp_server: str,
    smtp_port: int,
    email_user: str,
    email_password: str,
    msg,
    smtp_use_tls: bool,
) -> None:
    """实际执行 SMTP 发送的阻塞函数（由 asyncio.to_thread 调度）

    分步抛出更明确的异常上下文，便于上层日志定位失败步骤；
    statefully 关闭连接，避免 server.quit() 异常掩盖原始错误。
    """
    server = None
    step = "connect"
    try:
        # 1) 建立连接
        if smtp_port == 465:
            server = smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=NOTIFICATION_TIMEOUT_SECONDS)
        else:
            server = smtplib.SMTP(smtp_server, smtp_port, timeout=NOTIFICATION_TIMEOUT_SECONDS)

        # 2) EHLO（部分服务器要求显式 EHLO 才接受后续命令）
        step = "ehlo"
        server.ehlo()

        # 3) STARTTLS（仅非 465 端口且开启 TLS 时）
        if smtp_port != 465 and smtp_use_tls:
            step = "starttls"
            server.starttls()
            server.ehlo()

        # 4) 登录
        step = "login"
        server.login(email_user, email_password)

        # 5) 发送
        step = "send"
        refused = server.send_message(msg)
        # smtplib在部分收件人被拒绝时返回字典而不抛异常，不能据此报告全部成功。
        if refused:
            raise _SMTPPartialDelivery(refused)
    except Exception as exc:
        # 在异常对象上记录失败步骤，便于上层中文日志识别
        try:
            setattr(exc, "_smtp_step", step)
        except Exception:
            pass
        raise
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                try:
                    server.close()
                except Exception:
                    pass


async def send_email_notification(
    config_data: Dict[str, Any],
    message: str,
    attachment_path: str = None,
    owner_id: Optional[int] = None,
    trigger_operation: str | None = None,
    client_ip: Optional[str] = None,
    record_log: bool = True,
) -> bool:
    """发送邮件通知

    将阻塞的 smtplib 调用放到线程池中执行，避免阻塞 asyncio 事件循环；
    分步记录错误，区分认证失败、服务器主动断开、连接失败等情况；
    网络异常和 SMTP 临时拒绝按公共策略重试，只记录最终审计结果。

    Args:
        config_data: 通知渠道邮件配置
        message: 邮件正文
        attachment_path: 附件路径
        owner_id: 触发用户ID（触发账号归属用户）
        trigger_operation: 触发操作枚举值；未提供时不写入邮件日志
        client_ip: 客户端IP
        record_log: 是否写入邮件发送日志
    Returns:
        是否发送成功
    """
    async def _record(success: bool, reason: str, email: Optional[str] = None) -> None:
        """记录一条邮件发送日志；email 缺省时取配置中的收件邮箱"""
        if not record_log or not trigger_operation:
            return
        await record_email_log(
            recipient_email=(email if email is not None else (config_data.get('recipient_email') or '')),
            trigger_operation=trigger_operation,
            success=success,
            owner_id=owner_id,
            client_ip=client_ip,
            result_message=reason,
        )

    try:
        smtp_server = (config_data.get('smtp_server') or '').strip()
        try:
            smtp_port = int(config_data.get('smtp_port', 587) or 587)
        except (TypeError, ValueError):
            logger.warning("📱 邮件通知 smtp_port 配置无效，跳过发送")
            await _record(False, "邮件通知 smtp_port 配置无效")
            return False
        email_user = (config_data.get('email_user') or '').strip()
        email_password = config_data.get('email_password') or ''
        recipient_email = (config_data.get('recipient_email') or '').strip()

        # 默认: 465 用 SSL, 587 用 STARTTLS, 25 不加密；显式 smtp_use_tls 可覆盖
        raw_use_tls = config_data.get('smtp_use_tls')
        if raw_use_tls is None:
            smtp_use_tls = (smtp_port == 587)
        else:
            try:
                # 兼容JSON布尔值与旧字符串false/0/off；未知值必须明确报错。
                tls_value = raw_use_tls.strip() if isinstance(raw_use_tls, str) else raw_use_tls
                smtp_use_tls = _SMTP_TLS_VALUE.validate_python(tls_value)
            except ValidationError as error:
                raise ValueError("邮件通知 smtp_use_tls 配置无效，请填写 true 或 false") from error

        if not all([smtp_server, email_user, email_password, recipient_email]):
            logger.warning("📱 邮件通知配置不完整")
            await _record(False, "邮件通知配置不完整")
            return False

        # 检查配置是否包含中文占位符或无效字符
        def is_valid_config(value: str) -> bool:
            """检查配置值是否有效（不包含中文或占位符）"""
            if not value:
                return False
            # 检查是否包含中文字符
            if re.search(r'[\u4e00-\u9fff]', value):
                return False
            # 检查是否是示例占位符
            if 'example' in value.lower() or '你的' in value or '接收' in value:
                return False
            return True

        # 验证邮箱配置
        if not is_valid_config(email_user) or not is_valid_config(recipient_email):
            logger.warning(f"📱 邮件配置包含无效值或占位符，跳过发送")
            await _record(False, "邮件配置包含无效值或占位符")
            return False

        msg = MIMEMultipart()
        msg['From'] = email_user
        msg['To'] = recipient_email
        msg['Subject'] = "闲鱼自动回复通知"
        msg.attach(MIMEText(message, 'plain', 'utf-8'))

        if attachment_path and os.path.exists(attachment_path):
            try:
                with open(attachment_path, 'rb') as f:
                    img_data = f.read()
                filename = os.path.basename(attachment_path)
                if attachment_path.lower().endswith(('.png', '.jpg', '.jpeg', '.gif')):
                    img = MIMEImage(img_data)
                    img.add_header('Content-Disposition', 'attachment', filename=filename)
                    msg.attach(img)
                else:
                    attach = MIMEApplication(img_data)
                    attach.add_header('Content-Disposition', 'attachment', filename=filename)
                    msg.attach(attach)
            except Exception as e:
                logger.error(f"📱 添加邮件附件失败: {e}")

        last_error = "邮件通知发送失败"

        async def send_once() -> bool:
            """等待 SMTP 线程完成本次发送，不在上次操作仍运行时重试。"""
            nonlocal last_error
            try:
                await asyncio.to_thread(
                    _send_smtp_message_blocking,
                    smtp_server,
                    smtp_port,
                    email_user,
                    email_password,
                    msg,
                    smtp_use_tls,
                )
                return True
            except _SMTPPartialDelivery:
                raise
            except smtplib.SMTPRecipientsRefused as exc:
                # send_message 抛出的全拒发生于 RCPT 阶段，未进入 DATA，可以重试临时拒绝。
                if not exc.recipients or not all(400 <= code < 500 for code, _ in exc.recipients.values()):
                    raise
                last_error = f"SMTP 暂时拒绝全部收件人: {exc}"
            except smtplib.SMTPResponseException as exc:
                if not 400 <= exc.smtp_code < 500:
                    raise
                last_error = f"SMTP 临时拒绝[{getattr(exc, '_smtp_step', 'unknown')}]: {exc}"
            except smtplib.SMTPServerDisconnected as exc:
                last_error = f"邮件服务器连接中断[{getattr(exc, '_smtp_step', 'unknown')}]: {exc}"
            except smtplib.SMTPException:
                # 未分类的协议错误不能确认可重试。
                raise
            except OSError as exc:
                last_error = f"邮件网络错误[{getattr(exc, '_smtp_step', 'unknown')}]: {exc}"
            logger.error("📱 {}", last_error)
            return False

        sent = await retry_notification("邮件", send_once)

    except Exception as e:
        last_error = f"发送邮件通知异常[{getattr(e, '_smtp_step', 'unknown')}]: {e}"
        logger.exception("📱 {}", last_error)
        sent = False

    if sent:
        logger.info("📱 邮件通知发送成功: {}", recipient_email)
        await _record(True, f"邮件通知发送成功: {recipient_email}")
    else:
        await _record(False, last_error)
    return sent
