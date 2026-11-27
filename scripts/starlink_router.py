#!/usr/bin/env python3
"""Read-only router collector. Uses firmware descriptors, never router settings."""
from __future__ import annotations

import argparse
from collections import namedtuple
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.starlink_clients import connect, client_key, packed, scrub, state, write_history, write_snapshot

STOP = threading.Event()
ALLOWED = {'wifi_get_clients', 'wifi_get_client_history', 'get_status', 'get_history',
           'get_device_info', 'get_diagnostics', 'get_network_interfaces',
           'get_persistent_stats', 'get_radio_stats', 'get_ping', 'wifi_get_ping_metrics',
           'wifi_backhaul_stats'}


class Router:
    def __init__(self, address):
        import grpc
        from grpc_reflection.v1alpha.proto_reflection_descriptor_database import ProtoReflectionDescriptorDatabase
        from google.protobuf import descriptor_pool, message_factory
        Details = namedtuple('Details', 'method timeout metadata credentials wait_for_ready compression')

        class Deadline(grpc.StreamStreamClientInterceptor):
            def intercept_stream_stream(self, continuation, details, iterator):
                return continuation(Details(details.method, details.timeout or 4, details.metadata,
                                            details.credentials, details.wait_for_ready, details.compression), iterator)

        raw = grpc.insecure_channel(address)
        self.channel = grpc.intercept_channel(raw, Deadline())
        try:
            grpc.channel_ready_future(raw).result(timeout=4)
            pool = descriptor_pool.DescriptorPool(ProtoReflectionDescriptorDatabase(self.channel))
            self.request_type = message_factory.GetMessageClass(pool.FindMessageTypeByName('SpaceX.API.Device.Request'))
            response = message_factory.GetMessageClass(pool.FindMessageTypeByName('SpaceX.API.Device.Response'))
            self.handle = self.channel.unary_unary('/SpaceX.API.Device.Device/Handle',
                request_serializer=self.request_type.SerializeToString, response_deserializer=response.FromString)
        except Exception:
            self.channel.close()
            raise
        self.unavailable = {}

    def close(self):
        self.channel.close()

    def call(self, name, params=None, target=None):
        if name not in ALLOWED:
            raise ValueError('Only approved read-only requests are allowed')
        import grpc
        from google.protobuf import json_format
        scope = target or ((params or {}).get('mac_address') if name == 'wifi_get_client_history' else None)
        capability = name + (':'+str(scope) if scope else '')
        if capability in self.unavailable:
            return None
        if name not in self.request_type.DESCRIPTOR.fields_by_name:
            self.unavailable[capability] = 'NOT_IN_FIRMWARE'
            return None
        try:
            request = self.request_type(**{name: params or {}})
            if target:
                request.target_id = target
            response = self.handle(request, timeout=4)
            result = json_format.MessageToDict(response, preserving_proto_field_name=True,
                always_print_fields_with_no_presence=True)
            return scrub(result)
        except grpc.RpcError as exc:
            if exc.code() in (grpc.StatusCode.UNIMPLEMENTED, grpc.StatusCode.PERMISSION_DENIED,
                              grpc.StatusCode.UNAUTHENTICATED):
                self.unavailable[capability] = exc.code().name
                return None
            raise


def collect(router, conn, *, full=False):
    response = router.call('wifi_get_clients')
    if response is None or 'wifi_get_clients' not in response:
        raise RuntimeError('Client list unavailable')
    now = time.time()
    clients = response['wifi_get_clients'].get('clients', [])
    with conn:
        write_snapshot(conn, clients, now)
        state(conn, 'health', {'time': now, 'ok': True, 'clients': len(clients),
                               'unavailable': dict(router.unavailable)})
    if full:
        data = {}
        errors = {}
        for name in ('get_status', 'get_history', 'get_device_info', 'get_diagnostics',
                     'get_network_interfaces', 'get_persistent_stats', 'get_radio_stats',
                     'get_ping', 'wifi_get_ping_metrics', 'wifi_backhaul_stats'):
            if STOP.is_set():
                break
            try:
                result = router.call(name)
                if result is not None:
                    data[name] = result
            except Exception as exc:
                errors[name] = error_code(exc)
        # Firmware descriptors, not a static field subset, preserve new metrics.
        histories = 0
        for client in clients:
            if STOP.is_set():
                break
            if client.get('role') != 'CLIENT':
                continue
            try:
                params = {k: client[k] for k in ('mac_address', 'client_id') if k in client}
                result = router.call('wifi_get_client_history', params)
                if result and 'wifi_get_client_history' in result:
                    with conn:
                        write_history(conn, client_key(client), result['wifi_get_client_history'])
                    histories += 1
            except Exception as exc:
                errors['client_history'] = error_code(exc)
        # A mesh node may publish its own status; read it through the controller.
        nodes = {}
        for client in clients:
            target = client.get('device_id')
            if client.get('role') == 'REPEATER' and target and not STOP.is_set():
                try:
                    result = router.call('get_status', target=target)
                    if result:
                        nodes[target] = result
                except Exception as exc:
                    errors['mesh_status'] = error_code(exc)
        data['mesh_nodes'] = nodes
        data['time'] = time.time()
        with conn:
            state(conn, 'router', data)
            conn.execute('INSERT OR REPLACE INTO router_samples VALUES (?, ?)', (data['time'], packed(data)))
            state(conn, 'capabilities', {'time': data['time'], 'available': [k for k in data if k.startswith('get_')],
                'unavailable': dict(router.unavailable), 'errors': errors, 'histories': histories})


def error_code(exc):
    return exc.code().name if hasattr(exc, 'code') else type(exc).__name__


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', default='192.168.1.1:9000')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: STOP.set())
    (ROOT / 'logs').mkdir(exist_ok=True)
    logger = logging.getLogger('starlink_router')
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(ROOT / 'logs/starlink-router.log', maxBytes=1_000_000, backupCount=2)
    logger.addHandler(handler)
    conn, router = connect(), None
    next_full, delay = 0, 5
    try:
        while not STOP.is_set():
            started = time.monotonic()
            try:
                if router is None:
                    router = Router(args.address)
                full = started >= next_full
                collect(router, conn, full=full)
                if full:
                    next_full = time.monotonic() + 60
                delay = 5
                if args.once:
                    print(json.dumps({'status': 'ok', 'full_snapshot': full}))
                    return 0
                STOP.wait(max(0, 5-(time.monotonic()-started)))
            except Exception as exc:
                code = error_code(exc)
                with conn:
                    state(conn, 'health', {'time': time.time(), 'ok': False, 'error': code})
                logger.warning(json.dumps({'event': 'router_read_failed', 'code': code, 'retry_seconds': delay}))
                if router:
                    router.close()
                    router = None
                if args.once:
                    print(json.dumps({'status': 'error', 'code': code}))
                    return 1
                STOP.wait(delay)
                delay = min(delay*2, 60)
    finally:
        if router:
            router.close()
        conn.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
