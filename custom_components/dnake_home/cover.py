import asyncio
import logging
import time
from datetime import timedelta

from homeassistant.components.cover import CoverEntity, CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from .core.assistant import assistant
from .core.constant import DOMAIN, MANUFACTURER

_LOGGER = logging.getLogger(__name__)


def load_covers(device_list):
    covers = [DnakeCover(device) for device in device_list if device.get("ty") == 514]
    _LOGGER.info(f"find cover num: {len(covers)}")
    assistant.entries["cover"] = covers


def update_covers_state(states):
    covers = assistant.entries["cover"]
    for cover in covers:
        if cover.is_opening or cover.is_closing:
            return
        state = next((state for state in states if state.get('devType') == 514 and cover.is_hint_state(state)), None)
        if state:
            cover.update_state(state)


async def async_setup_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
):
    cover_list = assistant.entries["cover"]
    if cover_list:
        async_add_entities(cover_list)


class DnakeCover(CoverEntity):

    def __init__(self, device):
        self._name = device.get("na")
        self._dev_no = device.get("nm")
        self._dev_ch = device.get("ch")
        self._current_level = device.get("level", 0)
        self._target_level = self._current_level
        self._level_refresher_cancel = None

    def is_hint_state(self, state):
        return state.get("devNo") == self._dev_no and state.get("devCh") == self._dev_ch

    @property
    def unique_id(self):
        return f"dnake_cover_{self._dev_no}_{self._dev_ch}"

    @property
    def device_info(self):
        return DeviceInfo(
            identifiers={(DOMAIN, f"cover_{self._dev_no}_{self._dev_ch}")},
            name=self._name,
            manufacturer=MANUFACTURER,
            model="窗帘控制",
            via_device=(DOMAIN, "gateway"),
        )

    @property
    def should_poll(self):
        return False

    @property
    def name(self):
        return self._name

    @property
    def assumed_state(self):
        """网关对 ty=514 通道没有行程回传，只能假定状态，不能谎报开合。"""
        return True

    @property
    def is_closed(self):
        # 该通道的 level 恒为 0（网关从未驱动真实电机），据此判断"已关闭"会与
        # 米家/其他电机实体互相矛盾，因此返回 None（未知）。
        return None

    @property
    def is_opening(self):
        return self._target_level > self._current_level

    @property
    def is_closing(self):
        return self._target_level < self._current_level

    @property
    def current_cover_position(self):
        # 无位置回传，返回 None 让 HA 显示"未知"而不是 0%
        return None

    @property
    def supported_features(self):
        return (
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.STOP
                | CoverEntityFeature.SET_POSITION
        )

    async def async_close_cover(self, **kwargs):
        await self.async_set_cover_position(position=0)

    async def async_open_cover(self, **kwargs):
        await self.async_set_cover_position(position=100)

    async def async_set_cover_position(self, **kwargs):
        target_level = int((kwargs.get("position", 0) / 100) * 254)
        is_success = await self.hass.async_add_executor_job(
            assistant.set_level,
            self._dev_no,
            self._dev_ch,
            target_level,
        )
        if is_success:
            self._target_level = target_level
            self._start_schedule_update()
        else:
            _LOGGER.error("set cover position fail")

    async def async_stop_cover(self, **kwargs):
        is_success = await self.hass.async_add_executor_job(
            assistant.stop,
            self._dev_no,
            self._dev_ch,
        )
        if is_success:
            self._stop_schedule_update()
            await asyncio.sleep(1)
            await self._async_refresh_level()

    def _start_schedule_update(self):
        self._stop_schedule_update()
        self._schedule_started = time.time()
        self._level_refresher_cancel = async_track_time_interval(
            self.hass,
            self._do_schedule_update,
            timedelta(milliseconds=500),
        )

    async def _do_schedule_update(self, now=None):
        await self._async_refresh_level(update_target_level=False)
        # 无行程回传的通道（level 恒 0）会永远追不上 target，最多轮询 45s 后收手
        if (self._current_level == self._target_level
                or time.time() - self._schedule_started > 45):
            self._stop_schedule_update()

    def _stop_schedule_update(self):
        if self._level_refresher_cancel:
            self._level_refresher_cancel()
            self._level_refresher_cancel = None

    async def _async_refresh_level(self, update_target_level=True):
        state = await self.hass.async_add_executor_job(
            assistant.read_dev_state,
            self._dev_no,
            self._dev_ch,
        )
        if state and state.get("result") == "ok":
            self.update_state(state, update_target_level=update_target_level)

    def update_state(self, state, update_target_level=True):
        current_level = state.get("level", 0)
        self._current_level = current_level
        if update_target_level:
            self._target_level = current_level
        if self.hass is not None:
            self.async_write_ha_state()
