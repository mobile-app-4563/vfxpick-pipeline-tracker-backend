CREATE TABLE IF NOT EXISTS cell_change_history (
    id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
    grid                VARCHAR(40)  NOT NULL,
    row_id              VARCHAR(100) NOT NULL,
    field               VARCHAR(80)  NOT NULL,
    old_value           TEXT         DEFAULT NULL,
    new_value           TEXT         DEFAULT NULL,
    changed_by_user_id  VARCHAR(20)  NOT NULL,
    changed_by_name     VARCHAR(100) DEFAULT NULL,
    batch_id            VARCHAR(40)  DEFAULT NULL,
    source              VARCHAR(40)  DEFAULT NULL,
    changed_at          TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    INDEX idx_cch_cell (grid, row_id, field, changed_at),
    INDEX idx_cch_row (grid, row_id, changed_at),
    INDEX idx_cch_actor (changed_by_user_id, changed_at),
    INDEX idx_cch_batch (batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
