from nicegram_crawler.core.config.settings import RuntimeSettings
from nicegram_crawler.notifications.routing import Channel, ChannelRouter


def test_internal_channels_fall_back_to_crawler_channel():
    settings = RuntimeSettings(
        telegram_channel_crawler_id='-1001',
        telegram_channel_system_logs_id=None,
        telegram_channel_watchtower_id=None,
        telegram_channel_intelligence_id=None,
        telegram_channel_review_desk_id=None,
    )
    router = ChannelRouter(settings)
    assert router.resolve(Channel.SYSTEM_LOGS).target == '-1001'
    assert router.resolve(Channel.INTELLIGENCE).target == '-1001'


def test_public_changelog_does_not_fall_back():
    settings = RuntimeSettings(telegram_channel_crawler_id=None)
    router = ChannelRouter(settings)
    try:
        router.resolve(Channel.CHANGELOG)
    except Exception as e:
        assert 'not configured' in str(e)
    else:
        raise AssertionError('expected failure')
