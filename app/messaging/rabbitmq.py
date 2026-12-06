from dataclasses import dataclass

import aio_pika
from aio_pika import ExchangeType
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractQueue

from app.core.config import Settings


@dataclass(frozen=True)
class RabbitMQTopology:
    exchange: AbstractExchange
    retry_exchange: AbstractExchange
    dlx_exchange: AbstractExchange
    queue: AbstractQueue
    retry_queue: AbstractQueue
    dlq: AbstractQueue


async def declare_rabbitmq_topology(channel: AbstractChannel, settings: Settings) -> RabbitMQTopology:
    """Declare durable RabbitMQ exchanges and queues for primary, retry, and dead-letter flows."""
    exchange = await channel.declare_exchange(
        settings.rabbitmq_exchange,
        ExchangeType.TOPIC,
        durable=True,
    )
    retry_exchange = await channel.declare_exchange(
        settings.rabbitmq_retry_exchange,
        ExchangeType.DIRECT,
        durable=True,
    )
    dlx_exchange = await channel.declare_exchange(
        settings.rabbitmq_dlx,
        ExchangeType.DIRECT,
        durable=True,
    )

    queue = await channel.declare_queue(settings.rabbitmq_queue, durable=True)
    await queue.bind(exchange, routing_key="order.#")

    retry_queue = await channel.declare_queue(
        settings.rabbitmq_retry_queue,
        durable=True,
        arguments={
            "x-dead-letter-exchange": settings.rabbitmq_exchange,
            "x-dead-letter-routing-key": "order.retry_ready",
        },
    )
    await retry_queue.bind(retry_exchange, routing_key="order.retry")

    dlq = await channel.declare_queue(settings.rabbitmq_dlq, durable=True)
    await dlq.bind(dlx_exchange, routing_key="order.dlq")

    return RabbitMQTopology(
        exchange=exchange,
        retry_exchange=retry_exchange,
        dlx_exchange=dlx_exchange,
        queue=queue,
        retry_queue=retry_queue,
        dlq=dlq,
    )


async def publish_persistent_message(
    exchange: AbstractExchange,
    *,
    body: bytes,
    routing_key: str,
    event_id: str,
    correlation_id: str,
    headers: dict | None = None,
    expiration_seconds: float | None = None,
) -> None:
    message = aio_pika.Message(
        body=body,
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        content_type="application/json",
        message_id=event_id,
        correlation_id=correlation_id,
        headers=headers or {},
        expiration=expiration_seconds,
    )
    await exchange.publish(message, routing_key=routing_key)
