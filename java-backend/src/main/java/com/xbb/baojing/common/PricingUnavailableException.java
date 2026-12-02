package com.xbb.baojing.common;

/**
 * 定价 409 的<b>可判定</b>标记，对应 Python 侧
 * {@code backend/services/pricing.py::PricingUnavailable}。
 *
 * <p>为什么需要一个独立类型而不是靠 {@code status == 409} 判断：将来账务侧要做
 * 「这家企业定不出价就显示一行红字、而不是整页报错」的逐企业降级时，它必须只捕
 * <b>定价</b>造成的 409。如果捕任意 409，谁在同一条调用链上抛一个别的 409
 * （账户状态异常之类），就会被错贴成「定价异常」并把金额置空，真实原因被改写。
 */
public class PricingUnavailableException extends ApiException {

    public PricingUnavailableException(String detail) {
        super(409, detail);
    }
}
