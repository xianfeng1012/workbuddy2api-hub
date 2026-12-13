"""识图相关的模型门控：显式 effort 白名单 / PRO 模型兜底名单。

2026-12-09 实测（CN 号池，6 个免费「体验版」账号）暴露的两个缺陷：

  1. `glm-5v-turbo` 是原生视觉型号，上游要求请求显式带 `reasoning_effort`，
     不带就回 400 / code 11150「the reasoning effort value is not supported
     by the current model」。`ensure_explicit_effort()` 的名单里原本只有
     `glm-5.1`，漏了这个，于是客户端不传档位时整轮直接失败——它恰好是号池里
     唯一的原生视觉模型，等于识图能力最强的那条路是断的。

  2. `hy3` 需要付费账号（上游回 11158「is not allowed for user type
     [personal_free_user]」）。本号池的上游 `/v3/config` 从未下发过
     `modelTiers`（`ingested_at()` 一直是 None），于是
     `wb_tiers.requires_pro()` 永远返回 False——「只列可用模型」的开关
     对它完全无效，客户端从 `/v1/models` 选到它就撞 11158。

要钉住的行为：

  - `EXPLICIT_EFFORT_MODELS` 含 `glm-5v-turbo`（与 `glm-5.1` 并列）；
  - `ensure_explicit_effort()` 只对名单内的模型补档位，名单外字节不变；
  - `BUNDLED_PRO_MODELS` 里的模型即使上游没下发 tier 地图也判定为 PRO；
  - 上游真下发了 tier 地图时，语义不被内置名单改变。

    python tests/_test_vision_model_gating.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import wb_proxy as P
import wb_tiers


class ExplicitEffortModelsTests(unittest.TestCase):
    def test_glm5v_turbo_is_listed(self):
        """glm-5v-turbo 必须在显式 effort 白名单里。"""
        self.assertIn("glm-5v-turbo", P.EXPLICIT_EFFORT_MODELS)

    def test_glm51_still_listed(self):
        """既有成员不能被这次改动挤掉。"""
        self.assertIn("glm-5.1", P.EXPLICIT_EFFORT_MODELS)

    def test_other_models_not_listed(self):
        """名单外的模型不补档位，出站字节不变。"""
        for model in ("deepseek-v4.1-flash", "kimi-k2.6", "hy3", "hy4"):
            self.assertNotIn(model, P.EXPLICIT_EFFORT_MODELS)

    def test_ensure_explicit_effort_fills_missing(self):
        """不传 reasoning_effort 时补一个合法档位。"""
        body = P.ensure_explicit_effort({}, "glm-5v-turbo")
        value = body.get("reasoning_effort")
        self.assertIsInstance(value, str)
        self.assertTrue(value.strip())
        self.assertNotEqual(value.strip().lower(), "none")

    def test_ensure_explicit_effort_keeps_client_value(self):
        """客户端自己给了档位就原样保留。"""
        body = P.ensure_explicit_effort({"reasoning_effort": "high"}, "glm-5v-turbo")
        self.assertEqual(body["reasoning_effort"], "high")

    def test_ensure_explicit_effort_leaves_others_alone(self):
        """名单外的模型不被改动。"""
        body = P.ensure_explicit_effort({}, "deepseek-v4.1-flash")
        self.assertNotIn("reasoning_effort", body)


class BundledProModelsTests(unittest.TestCase):
    def setUp(self):
        self._saved = wb_tiers.snapshot()
        wb_tiers.reset()

    def tearDown(self):
        wb_tiers.reset()

    def test_hy3_is_bundled_pro_without_tier_map(self):
        """上游没下发 tier 地图时，hy3 仍被内置名单标成 PRO。"""
        self.assertIsNone(wb_tiers.ingested_at("cn"))
        self.assertTrue(wb_tiers.bundled_pro_model("hy3"))
        self.assertTrue(wb_tiers.pro_only("hy3", "cn"))

    def test_hy3_x_is_bundled_pro(self):
        self.assertTrue(wb_tiers.bundled_pro_model("hy3-x"))
        self.assertTrue(wb_tiers.pro_only("hy3-x", "cn"))

    def test_requires_pro_keeps_the_upstream_semantics(self):
        """`requires_pro()` 只认上游 tier 地图。

        它决定的是「哪个账号能服务这个请求」，模型级限流不该把同账号的
        其他模型一起连坐，所以内置兜底名单不进这条路径。
        """
        self.assertFalse(wb_tiers.requires_pro("hy3", "cn"))

    def test_free_models_still_free(self):
        """普通模型不受内置名单影响。"""
        for model in ("deepseek-v4.1-flash", "kimi-k2.6", "hy4", "glm-5v-turbo"):
            self.assertFalse(wb_tiers.pro_only(model, "cn"), model)
            self.assertFalse(wb_tiers.bundled_pro_model(model), model)

    def test_unknown_model_not_pro(self):
        """不在名单里的未知模型仍按原逻辑判定。"""
        self.assertFalse(wb_tiers.requires_pro("some-unknown-model", "cn"))
        self.assertFalse(wb_tiers.pro_only("some-unknown-model", "cn"))

    def test_live_tier_map_still_wins(self):
        """上游真下发 tier 地图时语义不被内置名单改变。"""
        wb_tiers.ingest("cn", {"modelTiers": [
            {"enabled": True, "requiredUserType": "free",
             "modelIds": ["deepseek-v4.1-flash"]},
        ]})
        self.assertFalse(wb_tiers.requires_pro("deepseek-v4.1-flash", "cn"))
        self.assertFalse(wb_tiers.pro_only("deepseek-v4.1-flash", "cn"))
        self.assertTrue(wb_tiers.pro_only("hy3", "cn"))

    def test_empty_name(self):
        self.assertFalse(wb_tiers.requires_pro("", "cn"))
        self.assertFalse(wb_tiers.requires_pro(None, "cn"))
        self.assertFalse(wb_tiers.pro_only("", "cn"))
        self.assertFalse(wb_tiers.bundled_pro_model(None))


class ProOnlyDoesNotBlockSchedulingTests(unittest.TestCase):
    """内置名单只影响「模型清单」，不拦「账号能不能服务」。

    回归背景：把 hy3 塞进 `requires_pro()` 会让 `Account.ready(model="hy3")`
    对所有免费账号返回 False —— 于是同一个账号的**其他**模型也跟着不可用，
    「模型级限流不连坐同账号」这条前提就破了（#_test_window_cooldown_restore
    与 #_test_model_cooldowns 都用它当「其他模型」的样本）。
    """

    def test_ready_is_not_blocked_by_the_bundled_list(self):
        import wb_accounts
        account = wb_accounts.Account({"uid": "u", "realm": "cn",
                                       "accessToken": "t"}, None)
        self.assertFalse(getattr(account, "is_paid_user", False))
        self.assertTrue(account.ready(model="hy3"))

    def test_the_catalogue_still_hides_it_for_a_free_only_pool(self):
        """免费号池的模型清单里不该出现 hy3。"""
        self.assertTrue(wb_tiers.pro_only("hy3", "cn"))


if __name__ == "__main__":
    unittest.main()
