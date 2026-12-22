"""One native Bilibili video share per call. Only ever send to the resolved owner."""
import json
import time
import uuid

import profiles

RPC = "/bilibili.im.interface.v1.ImInterface/SendMsg"


def session(mid):
    try:
        info = json.loads((profiles.ROOT / "assistant-im.json").read_text())
        if info["mid"] != mid or info["expires"] < time.time() + 30:
            return None
        return info["access"] or None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def payload(data):
    return dict(id=str(data["aid"]), bvid=data["bv"], title=data["title"], headline=data["title"],
                source=5, thumb=data["cover_url"], author=data["uploader"],
                author_id=str(data["author_id"]))


def send(mid, data, access):
    import grpc
    from video_card_pb2 import ClientInfo, SendVideo, VideoMessage, VideoReceipt

    receiver = data["receiver_uid"]
    if (profiles.active.get() != "assistant" or not mid or not access or not receiver or receiver == mid
            or data.get("action") != "dm_owner" or profiles.credentials("assistant").get("mid") != mid):
        raise ValueError("Invalid sender or recipient")
    message = VideoMessage(sender_uid=mid, receiver_type=1, receiver_id=receiver,
                           msg_type=7, timestamp=int(time.time()), new_face_version=1,
                           content=json.dumps(payload(data), ensure_ascii=False, separators=(",", ":")))
    req = SendVideo(msg=message, dev_id=str(uuid.uuid4()).upper())
    # Match the TV QR login channel. A web session is not a native IM credential.
    app = ClientInfo(app_id=9, mobi_app="android_tv_yst", platform="android")
    headers = (("x-bili-device-bin", app.SerializeToString()), ("app-key", app.mobi_app),
               ("x-bili-mid", str(mid)), ("authorization", "identify_v1 " + access))
    with grpc.secure_channel("grpc.biliapi.net:443", grpc.ssl_channel_credentials(),
                             options=(("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))) as channel:
        submit = channel.unary_unary(RPC, request_serializer=SendVideo.SerializeToString,
                                    response_deserializer=VideoReceipt.FromString)
        try:
            result = submit(req, metadata=headers, timeout=10)
        except grpc.RpcError as exc:
            # Only a definite platform refusal may permit a separately authorized fallback.
            code = (exc.details() or "").split(":", 1)[0].strip()
            if code in ("-101", "-111", "-400", "-403", "-352", "-412", "-509", "-663"):
                return dict(code=int(code), message="B 站拒绝了客户端卡片请求。")
            raise
    if not result.msg_key:
        raise ValueError("Missing message receipt")
    return dict(code=0, data=dict(msg_key=str(result.msg_key)))
