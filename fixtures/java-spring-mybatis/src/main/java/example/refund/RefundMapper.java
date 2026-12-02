package example.refund;

import org.apache.ibatis.annotations.Select;

public interface RefundMapper {
    RefundReceipt findByRequestNo(String requestNo);
    int insert(RefundRequest request);
    int markAccepted(String requestNo, String acceptanceId);
    int updateFinalStatus(String acceptanceId, String finalStatus);

    @Select("SELECT count(*) FROM business.refund WHERE order_id = #{orderId}")
    long countByOrderId(long orderId);
}
